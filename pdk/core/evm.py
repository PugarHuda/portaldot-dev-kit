"""FailLens for EVM transactions on Portaldot V3 (pallet-revive's eth-rpc).

V3 runs Solidity, so most builder failures arrive as an Ethereum tx hash, not
an extrinsic. The eth-rpc supports ``debug_traceTransaction`` with the
``callTracer``, which gives the revert data of the deepest failing call. This
module turns that into a name:

- ``Error(string)`` / ``Panic(uint256)``: decoded locally;
- a custom error selector: looked up in the openchain signature database
  (skip with ``offline=True``);
- a revive dispatch error surfaced as text (e.g. "StorageDepositNotEnoughFunds"):
  matched against the KB by name, so the 101 curated V3 fixes apply.

Standard library only (urllib), like ``pdk.core.ai``.
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field

_SIG_DB = "https://api.openchain.xyz/signature-database/v1/lookup"

PANIC_CODES = {
    0x01: "assert(false)",
    0x11: "arithmetic overflow/underflow",
    0x12: "division or modulo by zero",
    0x21: "invalid enum value",
    0x22: "bad storage byte array encoding",
    0x31: "pop() on an empty array",
    0x32: "array index out of bounds",
    0x41: "out of memory / too large allocation",
    0x51: "call to an uninitialised function pointer",
}


@dataclass
class EvmDiagnosis:
    tx: str
    success: bool
    to: str | None = None
    function: str | None = None  # resolved signature of the called function, if known
    error: str | None = None  # e.g. "BadIndex()", 'Error("not owner")', "Panic(0x11)"
    reason: str | None = None  # human text: the require message or panic meaning
    raw_revert: str | None = None
    trace_error: str | None = None  # the tracer's own error string
    kb_hint: str | None = None  # an error NAME to look up in the KB (revive.* etc.)
    path: list[str] = field(default_factory=list)  # call frames down to the failing one


def rpc(url: str, method: str, params: list, timeout: float = 30) -> object:
    req = urllib.request.Request(
        url,
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        headers={"content-type": "application/json", "user-agent": "pdk"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — user-chosen RPC URL
        body = json.load(r)
    if "error" in body:
        raise RuntimeError(f"{method}: {body['error'].get('message', body['error'])}")
    return body["result"]


def lookup_selectors(selectors: list[str], timeout: float = 15) -> dict[str, str]:
    """Selector -> text signature via openchain; {} on any network failure."""
    sels = sorted({s for s in selectors if s and len(s) == 10})
    if not sels:
        return {}
    url = f"{_SIG_DB}?function={','.join(sels)}&filter=true"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"user-agent": "pdk"}), timeout=timeout) as r:  # noqa: S310
            res = json.load(r).get("result", {}).get("function", {})
    except Exception:  # noqa: BLE001 — the lookup is a nicety; decoding still works offline
        return {}
    return {s: hits[0]["name"] for s, hits in res.items() if hits}


def selectors_from_abi(path: str) -> dict[str, str]:
    """Selector -> signature for every function and error in an ABI file.

    Accepts a plain ABI list or a Foundry/Hardhat artifact (``{"abi": [...]}``).
    This is how a builder's own custom errors get named without any lookup.
    """
    from eth_utils import keccak  # transitive dep of substrate-interface

    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    abi = data["abi"] if isinstance(data, dict) else data
    out = {}
    for item in abi:
        if item.get("type") in ("function", "error"):
            sig = f"{item['name']}({','.join(_abi_type(i) for i in item.get('inputs', []))})"
            out["0x" + keccak(text=sig)[:4].hex()] = sig
    return out


def _abi_type(inp: dict) -> str:
    t = inp["type"]
    if t.startswith("tuple"):
        return f"({','.join(_abi_type(c) for c in inp.get('components', []))}){t[5:]}"
    return t


def abi_decode(types: list[str], data: bytes) -> list:
    """Decode a return tuple of uintN / address / bool / string only.

    ponytail: just the types pdk reads; reach for eth-abi if tuples or arrays are ever needed.
    """
    out = []
    for i, t in enumerate(types):
        word = data[32 * i : 32 * i + 32]
        if t == "string":
            out.append(_abi_string_at(data, int.from_bytes(word, "big")))
        elif t == "address":
            out.append("0x" + word[12:].hex())
        elif t == "bool":
            out.append(word[-1] == 1)
        else:
            out.append(int.from_bytes(word, "big"))
    return out


def _abi_string_at(data: bytes, off: int) -> str:
    n = int.from_bytes(data[off : off + 32], "big")
    return data[off + 32 : off + 32 + n].decode("utf-8", "replace")


def _abi_string(data: bytes) -> str:
    """Decode a single ABI-encoded ``string`` argument."""
    return _abi_string_at(data, int.from_bytes(data[0:32], "big"))


def decode_revert(data_hex: str | None) -> tuple[str | None, str | None, str | None]:
    """Return (error, reason, selector) for raw revert data."""
    if not data_hex or data_hex in ("0x", "0x0"):
        return None, None, None
    data = bytes.fromhex(data_hex[2:])
    sel = "0x" + data[:4].hex()
    if sel == "0x08c379a0" and len(data) >= 68:
        msg = _abi_string(data[4:])
        return f'Error("{msg}")', msg, sel
    if sel == "0x4e487b71" and len(data) >= 36:
        code = int.from_bytes(data[4:36], "big")
        return f"Panic(0x{code:02x})", PANIC_CODES.get(code, "unknown panic code"), sel
    return None, None, sel


def _failing_path(frame: dict, path: list[dict]) -> list[dict]:
    """Walk to the deepest frame that carries an error (the root cause)."""
    path = [*path, frame]
    for child in frame.get("calls") or []:
        if child.get("error"):
            return _failing_path(child, path)
    return path


_NAME = re.compile(r"\b([A-Z][A-Za-z]+)\b")


def diagnose(rpc_url: str, tx_hash: str, *, offline: bool = False, known: dict[str, str] | None = None) -> EvmDiagnosis | None:
    """Diagnose an EVM tx; None if the node doesn't know the hash."""
    receipt = rpc(rpc_url, "eth_getTransactionReceipt", [tx_hash])
    if receipt is None:
        return None
    ok = int(receipt.get("status", "0x0"), 16) == 1
    d = EvmDiagnosis(tx=tx_hash, success=ok, to=receipt.get("to"))
    tx = rpc(rpc_url, "eth_getTransactionByHash", [tx_hash]) or {}
    fn_sel = (tx.get("input") or "0x")[:10]
    if ok:
        d.function = (known or {}).get(fn_sel) or (lookup_selectors([fn_sel]) if not offline else {}).get(fn_sel)
        return d

    trace = rpc(rpc_url, "debug_traceTransaction", [tx_hash, {"tracer": "callTracer"}])
    frames = _failing_path(trace, [])
    leaf = frames[-1]
    d.trace_error = leaf.get("error")
    d.raw_revert = leaf.get("output")
    d.error, d.reason, sel = decode_revert(d.raw_revert)
    d.path = [f"{f.get('type', 'CALL')} {f.get('to') or '(create)'}" for f in frames]

    known = known or {}
    names = {} if offline else lookup_selectors([x for x in (fn_sel, sel or "") if x not in known])
    names.update(known)
    d.function = names.get(fn_sel)
    if d.error is None and sel:
        d.error = names.get(sel, f"custom error {sel}")

    # A non-revert failure (out of gas, a revive dispatch error) shows up as text.
    if d.trace_error and d.trace_error != "execution reverted":
        m = _NAME.findall(d.trace_error)
        d.kb_hint = next((w for w in m if len(w) > 6), None)
    # Custom errors are the contract's own vocabulary: never map them onto pallet KB entries.
    return d


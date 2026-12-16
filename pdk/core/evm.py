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


class RpcError(RuntimeError):
    """A JSON-RPC error; ``data`` keeps the revert bytes eth_call/estimateGas return."""

    def __init__(self, method: str, err: object) -> None:
        e = err if isinstance(err, dict) else {"message": err}
        super().__init__(f"{method}: {e.get('message', e)}")
        self.code = e.get("code")
        self.data = e.get("data")


def rpc(url: str, method: str, params: list, timeout: float = 30) -> object:
    req = urllib.request.Request(
        url,
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        headers={"content-type": "application/json", "user-agent": "pdk"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — user-chosen RPC URL
        body = json.load(r)
    if "error" in body:
        raise RpcError(method, body["error"])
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



# --- preflight: predict an EVM tx's outcome before sending it (pdk simulate --deploy/--call) ---

# ponytail: one fixed margin. Gas price drifts between blocks (5385 -> 5400 seen on the
# testnet) and wallets pad the estimated limit; below this headroom a send can flip to 1010.
HEADROOM = 1.3
EVM_DECIMALS = 18  # msg.value units; native POT has 14


def load_bytecode(path: str) -> str:
    """Creation bytecode from a Foundry/Hardhat artifact or a raw hex file."""
    with open(path, encoding="utf-8") as f:
        text = f.read().strip()
    bc: object = text
    if text.startswith("{"):
        bc = json.loads(text).get("bytecode")
        if isinstance(bc, dict):
            bc = bc.get("object")
    if not isinstance(bc, str) or not re.fullmatch(r"(0x)?[0-9a-fA-F]+", bc) or len(bc.removeprefix("0x")) < 2:
        raise ValueError(f"{path}: no creation bytecode found (expected an artifact with 'bytecode' or a hex file)")
    return bc if bc.startswith("0x") else "0x" + bc


def funding_verdict(gas: int, price: int, balance: int, value: int = 0) -> str:
    """'ok', 'tight' (under HEADROOM) or 'insufficient' (the pool answers 1010)."""
    cost = gas * price
    if balance < cost + value:
        return "insufficient"
    if balance < int(cost * HEADROOM) + value:
        return "tight"
    return "ok"


@dataclass
class Preflight:
    sender: str
    to: str | None  # None = contract creation
    value: int
    price: int
    balance: int
    gas: int | None = None
    verdict: str = "ok"  # ok | tight | insufficient | revert | error
    error: str | None = None  # decoded revert, e.g. "BadIndex()"
    reason: str | None = None
    raw_revert: str | None = None
    rpc_error: str | None = None

    @property
    def cost(self) -> int | None:
        return None if self.gas is None else self.gas * self.price


def preflight(rpc_url: str, sender: str, data: str, *, to: str | None = None, value: int = 0,
              known: dict[str, str] | None = None, offline: bool = False) -> Preflight:
    """Dry-run a deploy or call with eth_estimateGas and check the sender can pay for it.

    revive's estimateGas runs the code, so a revert comes back with its data; it does not
    check the balance, which the pool does later with an opaque 1010, so we do that here.
    """
    tx: dict = {"from": sender, "data": data}
    if to:
        tx["to"] = to
    if value:
        tx["value"] = hex(value)
    p = Preflight(sender=sender, to=to, value=value,
                  price=int(rpc(rpc_url, "eth_gasPrice", []), 16),
                  balance=int(rpc(rpc_url, "eth_getBalance", [sender, "latest"]), 16))
    try:
        p.gas = int(rpc(rpc_url, "eth_estimateGas", [tx]), 16)
    except RpcError as exc:
        if exc.code != 3:  # 3 = execution reverted; anything else is not a revert
            # value > balance is caught here (gas is not, see above): same 1010 at the pool.
            p.verdict = "insufficient" if "insufficient funds" in str(exc) else "error"
            p.rpc_error = str(exc)
            return p
        p.verdict, p.raw_revert = "revert", exc.data
        p.error, p.reason, sel = decode_revert(exc.data)
        if p.error is None and sel:
            names = dict(known or {})
            if sel not in names and not offline:
                names.update(lookup_selectors([sel]))
            p.error = names.get(sel, f"custom error {sel}")
        return p
    p.verdict = funding_verdict(p.gas, p.price, p.balance, value)
    return p


# --- Foundry broadcast logs (pdk debug --broadcast) ---

def broadcast_txs(path: str) -> list[dict]:
    """Every tx a ``forge script --broadcast`` run sent, with its outcome.

    ``path`` is a ``run-latest.json`` or a folder holding them (e.g. ``broadcast/``).
    status is "ok", "reverted" (mined, status 0) or "unmined" (no receipt: the pool
    dropped it, which on revive is usually the opaque 1010).
    """
    from pathlib import Path

    p = Path(path)
    files = sorted(p.rglob("run-latest.json")) if p.is_dir() else [p]
    out = []
    for f in files:
        run = json.loads(f.read_text("utf-8"))
        receipts = {r.get("transactionHash", "").lower(): r for r in run.get("receipts", [])}
        for t in run.get("transactions", []):
            h = (t.get("hash") or "").lower()
            r = receipts.get(h)
            status = "unmined" if r is None else ("ok" if int(r.get("status", "0x0"), 16) == 1 else "reverted")
            out.append({"file": str(f), "hash": t.get("hash"), "type": t.get("transactionType"),
                        "contract": t.get("contractName"), "function": t.get("function"), "status": status,
                        "raw": t.get("transaction") or {}})
    return out


def unmined_cause(rpc_url: str, raw: dict) -> str:
    """Why the pool dropped a broadcast tx: re-run its exact payload through preflight()."""
    sender = raw.get("from")
    if not sender:
        return "never mined: the pool dropped it (on revive usually 1010)"
    limit = int(raw.get("gas") or "0x0", 16)
    p = preflight(rpc_url, sender, raw.get("input") or raw.get("data") or "0x", to=raw.get("to"),
                  value=int(raw.get("value") or "0x0", 16))
    if p.verdict == "revert":
        return f"would revert now: {p.error or 'no revert data'}"
    if p.gas and limit and limit < p.gas:
        return (f"1010: gas limit {limit:,} is below what revive needs ({p.gas:,}). forge sized it from its "
                "local EVM simulation; re-run with --skip-simulation so the node estimates it")
    if p.verdict == "insufficient":
        return f"1010: balance {p.balance / 10**EVM_DECIMALS:,.4f} POT < gas × price + value"
    return "never mined, yet it passes a dry-run now: likely a nonce clash or a transient pool ban (1012); resend"


def project_selectors(start: str) -> dict[str, str]:
    """Selectors from every artifact in the Foundry project's ``out/`` that holds ``start``."""
    from pathlib import Path

    p = Path(start).resolve()
    root = next((q.parent for q in [p, *p.parents] if q.name == "broadcast"), None)
    out_dir = root / "out" if root else None
    known: dict[str, str] = {}
    if out_dir and out_dir.is_dir():
        for a in out_dir.rglob("*.json"):
            if "build-info" in a.parts:
                continue
            try:
                known.update(selectors_from_abi(str(a)))
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                continue  # ponytail: skip anything that isn't an ABI artifact
    return known

"""``pdk mcp``: FailLens as an MCP server, so AI coding agents can decode Portaldot errors.

Register it once, e.g. ``claude mcp add pdk -- pdk mcp``. The agent can then call:

- ``explain_error``: KB fix for "revive.AccountUnmapped" or a bare "AccountUnmapped";
- ``decode_module_error``: a raw ``Module { index, error }`` pair, to a name and fix (offline index);
- ``debug_evm_tx``: trace a Solidity tx on V3 and name the failure;
- ``hub_fixes``: community fixes from FailLens;
- ``simulate_evm``: dry-run a deploy or call before sending it (revert + the 1010 balance check).

Stdio transport, newline-delimited JSON-RPC 2.0. Standard library only: the
protocol surface used here is four methods, not worth an SDK dependency.
"""

from __future__ import annotations

import json
import sys

from pdk import __version__
from pdk.config import V3_EVM_RPC

PROTOCOL_VERSION = "2025-06-18"

TOOLS = [
    {
        "name": "explain_error",
        "description": "Explain a Portaldot runtime error and how to fix it, from pdk's verified knowledge base "
                       "(304 entries incl. all 58 pallet-revive errors). Accepts 'pallet.Error' or a bare 'Error'.",
        "inputSchema": {"type": "object", "properties": {"error": {"type": "string"}}, "required": ["error"]},
    },
    {
        "name": "decode_module_error",
        "description": "Decode a raw DispatchError Module { index, error } from a Portaldot chain into the error "
                       "name and a fix. 'runtime' is 'portaldot-v3' (Mainnet V3 / V3 testnet) or 'portaldot' (legacy 1002).",
        "inputSchema": {"type": "object", "properties": {
            "module": {"type": "integer"}, "error": {"type": "integer"},
            "runtime": {"type": "string", "enum": ["portaldot-v3", "portaldot"], "default": "portaldot-v3"}},
            "required": ["module", "error"]},
    },
    {
        "name": "debug_evm_tx",
        "description": "Diagnose an Ethereum-style (Solidity) transaction on Portaldot V3: traces it and returns the "
                       "called function, the revert (Error/Panic/custom error), and a KB fix when one applies.",
        "inputSchema": {"type": "object", "properties": {
            "tx_hash": {"type": "string"}, "rpc": {"type": "string", "default": V3_EVM_RPC},
            "abi_path": {"type": "string", "description": "Optional ABI / Foundry artifact to name custom errors."}},
            "required": ["tx_hash"]},
    },
    {
        "name": "hub_fixes",
        "description": "Community-contributed fixes from the FailLens contract, most upvoted first.",
        "inputSchema": {"type": "object", "properties": {"min_upvotes": {"type": "integer", "default": 0}}},
    },
    {
        "name": "simulate_evm",
        "description": "Dry-run a Solidity deploy or call on Portaldot V3 WITHOUT sending it: estimated gas and POT "
                       "cost, the decoded revert if it would revert, and whether the sender can pay (otherwise the "
                       "pool rejects it with an opaque '1010 Invalid Transaction'). Give 'artifact_path' to deploy, "
                       "or 'to' + 'data' to call. 'value_wei' uses 18 decimals.",
        "inputSchema": {"type": "object", "properties": {
            "from": {"type": "string", "description": "Sender EVM address (0x + 40 hex)."},
            "artifact_path": {"type": "string", "description": "Foundry/Hardhat artifact or hex file to deploy."},
            "to": {"type": "string"}, "data": {"type": "string", "default": "0x"},
            "value_wei": {"type": "string", "default": "0"},
            "rpc": {"type": "string", "default": V3_EVM_RPC},
            "node": {"type": "string", "description": "Dry-run through a node's ReviveApi instead of the eth-rpc: "
                     "'mainnet' (Mainnet V3 has no eth-rpc), 'testnet' or a ws URL. 'from' may then be SS58."}},
            "required": ["from"]},
    },
]


def _fix_for(name: str) -> dict:
    from pdk.core.decoder import DecodedError
    from pdk.core.knowledge import load_knowledge, lookup_fix

    pallet, _, err = name.rpartition(".")
    s = lookup_fix(DecodedError(pallet or "Unknown", err, "", ""), load_knowledge())
    return {"error": name, "known": s.known, "kbKey": s.matched_key, "summary": s.summary, "steps": s.steps}


def _index(runtime: str) -> dict[str, str]:
    from pathlib import Path

    from pdk.core.knowledge import load_error_index

    if runtime == "portaldot":
        return load_error_index()
    p = Path(__file__).resolve().parent.parent / "data" / "error_index.portaldot-v3.json"
    return json.loads(p.read_text("utf-8"))["index"]


def call_tool(name: str, args: dict) -> dict:
    if name == "explain_error":
        return _fix_for(args["error"].strip())
    if name == "decode_module_error":
        runtime = args.get("runtime", "portaldot-v3")
        hit = _index(runtime).get(f"{args['module']}.{args['error']}")
        if hit is None:
            return {"found": False, "runtime": runtime,
                    "hint": "Not in the shipped index for this runtime; check the runtime or run `pdk explain --live`."}
        return {"found": True, "runtime": runtime, **_fix_for(hit)}
    if name == "debug_evm_tx":
        from pdk.core import evm

        known = evm.selectors_from_abi(args["abi_path"]) if args.get("abi_path") else None
        d = evm.diagnose(args.get("rpc") or V3_EVM_RPC, args["tx_hash"], known=known)
        if d is None:
            return {"found": False, "hint": "Unknown EVM tx; if it's a Substrate extrinsic use `pdk debug <hash>`."}
        out = {"found": True, **d.__dict__}
        if d.kb_hint:
            out["fix"] = _fix_for(d.kb_hint)
        return out
    if name == "hub_fixes":
        from pdk.commands.kb import hub_fixes

        m = int(args.get("min_upvotes", 0))
        return {"fixes": [f for f in hub_fixes(V3_EVM_RPC) if f["upvotes"] >= m]}
    if name == "simulate_evm":
        from pdk.core import evm

        art, to = args.get("artifact_path"), args.get("to")
        if bool(art) == bool(to):
            raise ValueError("give exactly one of artifact_path (deploy) or to (call)")
        extra = (args.get("data") or "").removeprefix("0x")
        payload = (evm.load_bytecode(art) + extra) if art else "0x" + extra
        if args.get("node"):
            from pdk.core import revive
            from pdk.core.chain import connect
            from pdk.core.knowledge import build_live_index

            sub = connect(args["node"])
            live = build_live_index(sub)
            raw = bytes.fromhex(payload.removeprefix("0x"))
            np = revive.preflight(sub, args["from"], code=raw if art else None, dest=to, data=b"" if art else raw,
                                  value=int(args.get("value_wei") or 0) // 10**4,  # 18 -> 14 decimals
                                  error_name=lambda a, b: live.get(f"{a}.{b}"))
            out = {**np.__dict__, "cost": np.cost, "units": "native, 14 decimals", "chain": str(sub.chain),
                   "willFail": np.verdict in ("insufficient", "revert", "error")}
            if np.revert_data:
                out["error"] = evm.decode_revert(np.revert_data)[0] or (evm.selectors_from_abi(art) if art else {}).get(np.revert_data[:10])
            return out
        p = evm.preflight(args.get("rpc") or V3_EVM_RPC, args["from"], payload, to=to,
                          value=int(args.get("value_wei") or 0), known=evm.selectors_from_abi(art) if art else None)
        out = {**p.__dict__, "cost": p.cost, "willFail": p.verdict in ("insufficient", "revert", "error")}
        if p.verdict == "insufficient":
            out["fix"] = _fix_for("txpool.InvalidTransaction")
        return out
    raise KeyError(name)


def handle(msg: dict) -> dict | None:
    """One JSON-RPC message in, one response out (None for notifications)."""
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:  # notification, e.g. notifications/initialized
        return None
    if method == "initialize":
        result = {"protocolVersion": msg.get("params", {}).get("protocolVersion", PROTOCOL_VERSION),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "pdk", "version": __version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        p = msg.get("params", {})
        try:
            payload, is_error = call_tool(p.get("name", ""), p.get("arguments") or {}), False
        except KeyError as exc:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool or missing argument: {exc}"}}
        except Exception as exc:  # noqa: BLE001 — tool failures are results, so the agent can react
            payload, is_error = {"error": str(exc)}, True
        result = {"content": [{"type": "text", "text": json.dumps(payload, default=str)}], "isError": is_error}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def run() -> None:
    """Serve FailLens over MCP (stdio). Register: claude mcp add pdk -- pdk mcp"""
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            reply = handle(json.loads(line))
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()

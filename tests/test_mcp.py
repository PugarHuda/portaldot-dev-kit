"""pdk mcp: the JSON-RPC surface an AI agent sees."""

import json

from pdk.commands import mcp


def _call(name: str, arguments: dict) -> dict:
    r = mcp.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
    return json.loads(r["result"]["content"][0]["text"])


def test_handshake_and_listing() -> None:
    init = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["serverInfo"]["name"] == "pdk" and "tools" in init["result"]["capabilities"]
    assert mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    names = [t["name"] for t in mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
    assert names == ["explain_error", "decode_module_error", "debug_evm_tx", "hub_fixes", "simulate_evm"]


def test_explain_and_decode_offline() -> None:
    assert _call("explain_error", {"error": "AccountUnmapped"})["kbKey"] == "revive.AccountUnmapped"
    # 80.39 on V3 is Revive.ExecutionFailed (explicit V14 variant index, not position).
    assert _call("decode_module_error", {"module": 80, "error": 39})["kbKey"] == "revive.ExecutionFailed"
    assert _call("decode_module_error", {"module": 250, "error": 0})["found"] is False


def test_unknown_method_and_tool() -> None:
    assert mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"})["error"]["code"] == -32601
    assert mcp.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope"}})["error"]["code"] == -32602

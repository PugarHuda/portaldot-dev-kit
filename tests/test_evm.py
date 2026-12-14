"""FailLens for EVM txs (pdk debug --evm) and the Hub → KB pull (pdk kb --hub)."""

import json

from eth_abi import encode

from pdk.core import evm


def test_decode_revert_variants() -> None:
    msg = bytes.fromhex("08c379a0") + encode(["string"], ["not owner"])
    assert evm.decode_revert("0x" + msg.hex())[:2] == ('Error("not owner")', "not owner")
    assert evm.decode_revert("0x4e487b71" + "11".rjust(64, "0"))[:2] == ("Panic(0x11)", "arithmetic overflow/underflow")
    assert evm.decode_revert("0x1cdde67b") == (None, None, "0x1cdde67b")
    assert evm.decode_revert("0x") == (None, None, None)


def test_failing_path_follows_the_erroring_child() -> None:
    t = {"error": "execution reverted", "calls": [{"to": "0xa", "error": "x", "calls": [{"to": "0xb"}]}, {"to": "0xc"}]}
    assert [f.get("to") for f in evm._failing_path(t, [])] == [None, "0xa"]


def test_selectors_from_foundry_artifact(tmp_path) -> None:
    abi = [{"type": "error", "name": "Closed", "inputs": []},
           {"type": "function", "name": "award", "inputs": [{"type": "uint256"}, {"type": "uint256"}]},
           {"type": "event", "name": "Ignored", "inputs": []}]
    f = tmp_path / "A.json"
    f.write_text(json.dumps({"abi": abi}))
    assert evm.selectors_from_abi(str(f)) == {"0x1cdde67b": "Closed()", "0xce9bafe2": "award(uint256,uint256)"}


def test_diagnose_offline_uses_known_abi_and_keeps_custom_errors_out_of_kb(monkeypatch) -> None:
    replies = {
        "eth_getTransactionReceipt": {"status": "0x0", "to": "0xhub"},
        "eth_getTransactionByHash": {"input": "0xce9bafe2" + "00" * 64},
        "debug_traceTransaction": {"error": "execution reverted", "output": "0x1cdde67b"},
    }
    monkeypatch.setattr(evm, "rpc", lambda _u, m, _p: replies[m])
    d = evm.diagnose("http://x", "0xabc", offline=True, known={"0x1cdde67b": "Closed()", "0xce9bafe2": "award(uint256,uint256)"})
    assert (d.success, d.function, d.error, d.kb_hint) == (False, "award(uint256,uint256)", "Closed()", None)


def test_diagnose_maps_revive_failure_text_to_kb_name(monkeypatch) -> None:
    replies = {
        "eth_getTransactionReceipt": {"status": "0x0", "to": None},
        "eth_getTransactionByHash": {"input": "0x"},
        "debug_traceTransaction": {"error": "Module error: StorageDepositNotEnoughFunds", "output": "0x"},
    }
    monkeypatch.setattr(evm, "rpc", lambda _u, m, _p: replies[m])
    assert evm.diagnose("http://x", "0xabc", offline=True).kb_hint == "StorageDepositNotEnoughFunds"


def test_hub_fixes_sorted_by_upvotes(monkeypatch) -> None:
    from pdk.commands import kb

    rows = {0: ("0x" + "11" * 20, 1, 0, "a.B", "one"), 1: ("0x" + "22" * 20, 5, 0, "c.D", "two")}

    def fake_rpc(_u, _m, params):
        data = bytes.fromhex(params[0]["data"][2:])
        if len(data) == 4:  # fixCount()
            return "0x" + encode(["uint256"], [2]).hex()
        i = int.from_bytes(data[4:], "big")
        return "0x" + encode(["address", "uint32", "uint256", "string", "string"], list(rows[i])).hex()

    monkeypatch.setattr(evm, "rpc", fake_rpc)
    assert [f["key"] for f in kb.hub_fixes("http://x")] == ["c.D", "a.B"]

"""FailLens for EVM txs (pdk debug --evm) and the Hub → KB pull (pdk kb --hub)."""

import json

from pdk.core import evm


def _w(n: int) -> bytes:
    return n.to_bytes(32, "big")


def _str(t: str) -> bytes:
    b = t.encode()
    return _w(len(b)) + b.ljust((len(b) + 31) // 32 * 32, b"\0")


def _fix_row(author: str, up: int, tipped: int, key: str, body: str) -> bytes:
    head = bytes(12) + bytes.fromhex(author[2:]) + _w(up) + _w(tipped)
    k = _str(key)
    return head + _w(5 * 32) + _w(5 * 32 + len(k)) + k + _str(body)


def test_decode_revert_variants() -> None:
    msg = bytes.fromhex("08c379a0") + _w(32) + _str("not owner")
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
            return "0x" + _w(2).hex()
        i = int.from_bytes(data[4:], "big")
        return "0x" + _fix_row(*rows[i]).hex()

    monkeypatch.setattr(evm, "rpc", fake_rpc)
    assert [f["key"] for f in kb.hub_fixes("http://x")] == ["c.D", "a.B"]


def test_abi_decode_roundtrip() -> None:
    row = _fix_row("0x" + "ab" * 20, 3, 7, "revive.X", "a fix")
    assert evm.abi_decode(["address", "uint32", "uint256", "string", "string"], row) == ["0x" + "ab" * 20, 3, 7, "revive.X", "a fix"]


# --- pdk simulate --deploy / --call (preflight) ---

def _fake(replies: dict):
    def f(_u, m, _p):
        r = replies[m]
        if isinstance(r, Exception):
            raise r
        return r
    return f


def test_funding_verdict_thresholds() -> None:
    assert evm.funding_verdict(100, 10, 999) == "insufficient"
    assert evm.funding_verdict(100, 10, 1000) == "tight"
    assert evm.funding_verdict(100, 10, 1300) == "ok"
    assert evm.funding_verdict(100, 10, 1299, value=1) == "tight"


def test_load_bytecode_artifact_and_hex(tmp_path) -> None:
    a = tmp_path / "A.json"
    a.write_text(json.dumps({"bytecode": {"object": "0x6000"}, "abi": []}))
    h = tmp_path / "a.hex"
    h.write_text("6000\n")
    assert evm.load_bytecode(str(a)) == evm.load_bytecode(str(h)) == "0x6000"
    (tmp_path / "bad.json").write_text("{}")
    try:
        evm.load_bytecode(str(tmp_path / "bad.json"))
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_preflight_catches_the_1010_the_pool_would_hide(monkeypatch) -> None:
    monkeypatch.setattr(evm, "rpc", _fake({"eth_gasPrice": "0xa", "eth_getBalance": hex(500), "eth_estimateGas": hex(100)}))
    p = evm.preflight("u", "0x" + "11" * 20, "0x6000")
    assert (p.verdict, p.cost) == ("insufficient", 1000)


def test_preflight_names_a_revert_from_the_known_abi(monkeypatch) -> None:
    err = evm.RpcError("eth_estimateGas", {"code": 3, "message": "execution reverted", "data": "0x1cdde67b"})
    monkeypatch.setattr(evm, "rpc", _fake({"eth_gasPrice": "0x1", "eth_getBalance": "0x0", "eth_estimateGas": err}))
    p = evm.preflight("u", "0x" + "11" * 20, "0x", to="0x" + "22" * 20, known={"0x1cdde67b": "Closed()"}, offline=True)
    assert (p.verdict, p.error, p.gas) == ("revert", "Closed()", None)


def test_preflight_value_over_balance_is_insufficient(monkeypatch) -> None:
    err = evm.RpcError("eth_estimateGas", {"code": -32000, "message": "insufficient funds for gas * price + value"})
    monkeypatch.setattr(evm, "rpc", _fake({"eth_gasPrice": "0x1", "eth_getBalance": "0x0", "eth_estimateGas": err}))
    assert evm.preflight("u", "0x" + "11" * 20, "0x", value=5).verdict == "insufficient"


# --- pdk debug --broadcast (Foundry run-latest.json) ---

def test_broadcast_classifies_ok_reverted_unmined_and_names_errors_from_out(tmp_path) -> None:
    run_dir = tmp_path / "broadcast" / "D.s.sol" / "420420777"
    run_dir.mkdir(parents=True)
    (run_dir / "run-latest.json").write_text(json.dumps({
        "transactions": [{"hash": "0xAA", "transactionType": "CALL"}, {"hash": "0xbb", "transactionType": "CALL"},
                         {"hash": "0xcc", "transactionType": "CREATE", "contractName": "Hub"}],
        "receipts": [{"transactionHash": "0xaa", "status": "0x1"}, {"transactionHash": "0xBB", "status": "0x0"}],
    }))
    out = tmp_path / "out" / "Hub.sol"
    out.mkdir(parents=True)
    (out / "Hub.json").write_text(json.dumps({"abi": [{"type": "error", "name": "Closed", "inputs": []}]}))
    (tmp_path / "out" / "notes.json").write_text('{"not": "an artifact"}')
    assert [t["status"] for t in evm.broadcast_txs(str(tmp_path / "broadcast"))] == ["ok", "reverted", "unmined"]
    assert evm.project_selectors(str(run_dir / "run-latest.json")) == {"0x1cdde67b": "Closed()"}


def test_real_forge_run_1010_is_explained_as_a_gas_limit_too_low(monkeypatch) -> None:
    # A real `forge script --broadcast` on the V3 testnet (2026-12-16): forge's local EVM
    # simulation set gas 391,285; revive needed ~1.7e15, so the pool answered 1010.
    from pathlib import Path

    fixture = str(Path(__file__).parent / "fixtures" / "forge_run_1010.json")
    [t] = evm.broadcast_txs(fixture)
    assert (t["status"], t["hash"], t["function"]) == ("unmined", None, "submitFix(string,string)")
    monkeypatch.setattr(evm, "rpc", _fake({"eth_gasPrice": hex(5070), "eth_getBalance": hex(46 * 10**18),
                                           "eth_estimateGas": hex(1_706_551_448_957_221)}))
    cause = evm.unmined_cause("u", t["raw"])
    assert "391,285" in cause and "--skip-simulation" in cause

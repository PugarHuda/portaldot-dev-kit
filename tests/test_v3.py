"""V3 runtime support: network aliases, metadata-version routing, doctor notes."""

from types import SimpleNamespace

from pdk.commands.doctor import contracts_note
from pdk.core.chain import resolve_node_url
from pdk.core.events import decode_block_events, metadata_version


def _sub(version: int, records=()):
    meta = SimpleNamespace(value_object=[None, SimpleNamespace(index=version)])
    return SimpleNamespace(metadata=meta, get_events=lambda block_hash: [SimpleNamespace(value=r) for r in records])


def test_aliases_resolve_and_urls_pass_through() -> None:
    assert resolve_node_url("testnet") == "wss://test-node-v3.portaldot.dev"
    assert resolve_node_url(" MAINNET ") == "wss://live-v3-node.portaldot.dev"
    assert resolve_node_url("legacy") == "wss://mainnet.portaldot.io"
    assert resolve_node_url("ws://10.0.0.1:9944") == "ws://10.0.0.1:9944"


def test_metadata_version_defaults_to_legacy_for_doubles() -> None:
    assert metadata_version(_sub(14)) == 14
    assert metadata_version(SimpleNamespace()) == 13


def test_v14_events_use_stock_decoder_and_keep_extrinsic_index() -> None:
    records = [
        {"module_id": "System", "event_id": "ExtrinsicFailed", "extrinsic_idx": 2,
         "attributes": {"dispatch_error": {"Module": {"index": 60, "error": "0x28000000"}}, "dispatch_info": {}}},
        {"module_id": "Balances", "event_id": "Deposit", "extrinsic_idx": None, "attributes": ["5Gr", 7]},
    ]
    failed, deposit = decode_block_events(_sub(14, records), "0xabc")
    assert (failed.key, failed.extrinsic_idx, len(failed.args)) == ("System.ExtrinsicFailed", 2, 2)
    assert (deposit.extrinsic_idx, deposit.args) == (None, ["5Gr", 7])


def test_contracts_note_follows_the_runtime() -> None:
    assert "420420777" in contracts_note("PortaldotV3 Test", ["Contracts", "Revive"])
    mainnet = contracts_note("PortaldotV3 Live", ["Contracts", "Revive"])
    assert "Solidity" in mainnet and "420420777" not in mainnet  # testnet RPC must not leak to mainnet
    assert "ink! 3.x" in contracts_note("Portaldot Mainnet", ["Contracts"])
    assert "none" in contracts_note("x", ["Balances"])


def test_every_kb_key_names_a_real_error_on_some_runtime() -> None:
    """Typo guard: each curated key must exist on mainnet (1002) or portaldot-v3."""
    import json
    from pathlib import Path

    from pdk.core.knowledge import load_error_index, load_knowledge

    v3 = json.loads((Path(__file__).parent.parent / "pdk/data/error_index.portaldot-v3.json").read_text("utf-8"))
    names = {n.lower() for n in [*load_error_index().values(), *v3["index"].values()]}
    orphans = [k for k in load_knowledge() if not k.startswith(("dispatch.", "txpool.")) and k.lower() not in names]
    assert orphans == []


def test_live_index_uses_explicit_v14_variant_index() -> None:
    """portaldot-v3's Revive numbers its errors from 1; position would be off by one+."""
    from pdk.core.knowledge import build_live_index

    def err(value):
        return SimpleNamespace(value=value)

    v14 = SimpleNamespace(name="Revive", index=80, errors=[err({"name": "InvalidSchedule", "index": 1}), err({"name": "OutOfGas", "index": 3})])
    v13 = SimpleNamespace(name="Balances", index=5, errors=[err({"name": "VestingBalance"}), err({"name": "LiquidityRestrictions"})])
    live = build_live_index(SimpleNamespace(metadata=SimpleNamespace(pallets=[v14, v13])))
    assert live == {"80.1": "Revive.InvalidSchedule", "80.3": "Revive.OutOfGas",
                    "5.0": "Balances.VestingBalance", "5.1": "Balances.LiquidityRestrictions"}

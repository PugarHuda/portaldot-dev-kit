"""ReviveApi dry-run (pdk simulate --deploy/--call --node): SCALE layout of ContractResultV1."""

from pdk.core import revive


def _u128(n: int) -> bytes:
    return n.to_bytes(16, "little")


def _head(deposit_tag: int, deposit: int) -> bytes:
    w = revive._compact(5) + revive._compact(6)
    return w + revive._compact(3_379_024) + revive._compact(0) + bytes([deposit_tag]) + _u128(deposit) \
        + bytes([1]) + _u128(deposit) + _u128(77)


def test_compact_roundtrip() -> None:
    for n in (0, 63, 64, 16383, 16384, 2**30 - 1, 2**30, 2**64 - 1):
        assert revive._Reader(revive._compact(n)).compact() == n


def test_instantiate_ok_reads_weight_deposit_and_address() -> None:
    raw = _head(1, 14_037 * 10**12) + b"\x00" + (0).to_bytes(4, "little") + revive._vec(b"") + bytes.fromhex("ab" * 20)
    d = revive.decode_result(raw, instantiate=True)
    assert (d.ok, d.reverted, d.weight_ref_time, d.deposit, d.address) == (True, False, 3_379_024, 14_037 * 10**12, "0x" + "ab" * 20)


def test_call_revert_keeps_the_revert_bytes_and_refund_is_negative() -> None:
    raw = _head(0, 5) + b"\x00" + (1).to_bytes(4, "little") + revive._vec(bytes.fromhex("1cdde67b"))
    d = revive.decode_result(raw, instantiate=False)
    assert (d.reverted, d.return_data.hex(), d.deposit) == (True, "1cdde67b", -5)


def test_module_error_is_pallet_and_error_index() -> None:
    raw = _head(1, 0) + b"\x01" + b"\x03" + bytes([80]) + bytes([23, 0, 0, 0])
    d = revive.decode_result(raw, instantiate=True)
    assert (d.ok, d.module_error) == (False, (80, 23))

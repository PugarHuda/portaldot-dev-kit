"""Dry-run a Solidity deploy or call through the node itself (pallet-revive's ``ReviveApi``).

Mainnet V3 publishes no eth-rpc, so ``eth_estimateGas`` is not an option there. The runtime
still exposes ``ReviveApi_instantiate`` / ``ReviveApi_call`` over plain ``state_call``: the
same dry-run the ``revive.instantiate_with_code`` / ``revive.call`` extrinsics would get.

Layouts were read from the live runtime's V15 metadata (spec 3002/3003, ``...V1`` types):
ContractResult { weight_consumed, weight_required: Weight, storage_deposit,
max_storage_deposit: StorageDeposit, gas_consumed: u128, result: Result<_, DispatchError> }.
ponytail: a ~60-line SCALE reader for these fixed types instead of a v15 type-registry dependency;
if the runtime bumps the API to V2, ``versionDeclarations`` tells us and this needs a look.
"""

from __future__ import annotations

from dataclasses import dataclass

REVERT_FLAG = 1  # pallet_revive_uapi::ReturnFlags::REVERT


def _compact(n: int) -> bytes:
    if n < 1 << 6:
        return bytes([n << 2])
    if n < 1 << 14:
        return ((n << 2) | 1).to_bytes(2, "little")
    if n < 1 << 30:
        return ((n << 2) | 2).to_bytes(4, "little")
    b = n.to_bytes((n.bit_length() + 7) // 8, "little")
    return bytes([((len(b) - 4) << 2) | 3]) + b


def _vec(b: bytes) -> bytes:
    return _compact(len(b)) + b


class _Reader:
    def __init__(self, raw: bytes) -> None:
        self.b, self.i = raw, 0

    def take(self, n: int) -> bytes:
        out = self.b[self.i:self.i + n]
        if len(out) != n:
            raise ValueError("truncated ReviveApi result")
        self.i += n
        return out

    def u8(self) -> int:
        return self.take(1)[0]

    def uint(self, n: int) -> int:
        return int.from_bytes(self.take(n), "little")

    def compact(self) -> int:
        mode = self.b[self.i] & 3
        if mode == 0:
            return self.u8() >> 2
        if mode == 1:
            return self.uint(2) >> 2
        if mode == 2:
            return self.uint(4) >> 2
        n = (self.u8() >> 2) + 4
        return self.uint(n)

    def vec(self) -> bytes:
        return self.take(self.compact())

    def deposit(self) -> int:
        """StorageDeposit: Refund(u128) is negative, Charge(u128) positive."""
        tag, amount = self.u8(), self.uint(16)
        return -amount if tag == 0 else amount


@dataclass
class DryRun:
    weight_ref_time: int
    weight_proof_size: int
    deposit: int  # native units (14 decimals); negative = refund
    ok: bool  # dispatched (may still have reverted)
    reverted: bool = False
    return_data: bytes = b""
    address: str | None = None  # new contract, for instantiate
    module_error: tuple[int, int] | None = None  # (pallet index, error index) when not ok
    dispatch_error: str | None = None


def decode_result(raw: bytes, *, instantiate: bool) -> DryRun:
    r = _Reader(raw)
    r.compact(), r.compact()  # weight_consumed
    ref_time, proof_size = r.compact(), r.compact()  # weight_required
    deposit = r.deposit()
    r.deposit()  # max_storage_deposit
    r.uint(16)  # gas_consumed
    d = DryRun(ref_time, proof_size, deposit, ok=r.u8() == 0)
    if d.ok:
        flags, d.return_data = r.uint(4), r.vec()
        d.reverted = bool(flags & REVERT_FLAG)
        if instantiate:
            d.address = "0x" + r.take(20).hex()
        return d
    tag = r.u8()
    if tag == 3:  # DispatchError::Module { index, error: [u8; 4] }
        d.module_error = (r.u8(), r.take(4)[0])
    else:
        d.dispatch_error = {0: "Other", 1: "CannotLookup", 2: "BadOrigin", 4: "ConsumerRemaining",
                            5: "NoProviders", 6: "TooManyConsumers", 7: "Token", 8: "Arithmetic",
                            9: "Transactional", 10: "Exhausted", 11: "Corruption", 12: "Unavailable"}.get(tag, f"#{tag}")
    return d


def _state_call(substrate, method: str, payload: bytes) -> bytes:
    res = substrate.rpc_request("state_call", [method, "0x" + payload.hex()])["result"]
    return bytes.fromhex(res[2:])


def account_id(substrate, h160: str) -> bytes:
    """The AccountId32 behind a revive H160 (mapped account, or the 0xEE-padded fallback)."""
    return _state_call(substrate, "ReviveApi_account_id", bytes.fromhex(h160.removeprefix("0x")))


def dry_run(substrate, origin: bytes, *, code: bytes | None = None, dest: str | None = None,
            data: bytes = b"", value: int = 0) -> DryRun:
    """ReviveApi_instantiate (code given) or ReviveApi_call (dest given); nothing is submitted."""
    none = b"\x00"  # Option::None for gas_limit / storage_deposit_limit / salt: the node picks the max
    v = value.to_bytes(16, "little")
    if code is not None:
        payload = origin + v + none + none + b"\x00" + _vec(code) + _vec(data) + none  # Code::Upload
        return decode_result(_state_call(substrate, "ReviveApi_instantiate", payload), instantiate=True)
    payload = origin + bytes.fromhex(dest.removeprefix("0x")) + v + none + none + _vec(data)
    return decode_result(_state_call(substrate, "ReviveApi_call", payload), instantiate=False)


@dataclass
class NodePreflight:
    sender: str
    balance: int  # native units (14 decimals)
    verdict: str = "ok"  # ok | tight | insufficient | revert | error
    fee: int | None = None
    deposit: int | None = None
    address: str | None = None
    error: str | None = None  # "revive.AccountUnmapped" or a decoded revert like "Closed()"
    revert_data: str | None = None
    priced_by_probe: bool = False  # the sender couldn't pay, so the price came from a funded account

    @property
    def cost(self) -> int | None:
        return None if self.fee is None else self.fee + max(self.deposit or 0, 0)


HEADROOM = 1.1  # ponytail: fee + deposit are exact for this block; 10% covers state drift until it lands
_UNDERFUNDED = {"StorageDepositNotEnoughFunds", "StorageDepositLimitExhausted"}


def preflight(substrate, sender: str, *, code: bytes | None = None, dest: str | None = None,
              data: bytes = b"", value: int = 0, error_name=None) -> NodePreflight:
    """Price and dry-run a deploy/call as the extrinsic the sender would submit (no eth-rpc needed).

    ``sender`` is an SS58 address or a revive H160. ``error_name(pallet_idx, err_idx)`` names
    module errors (pdk's error index). ``value`` is in native units.
    """
    from substrateinterface import Keypair

    if sender.startswith("0x") and len(sender) == 42:
        origin = account_id(substrate, sender)
    else:
        origin = bytes.fromhex(substrate.ss58_decode(sender))
    ss58 = substrate.ss58_encode("0x" + origin.hex())
    acct = substrate.query("System", "Account", [ss58]).value["data"]
    p = NodePreflight(sender=sender, balance=int(acct["free"]))

    d = dry_run(substrate, origin, code=code, dest=dest, data=data, value=value)
    name = error_name(*d.module_error) if (d.module_error and error_name) else None
    if not d.ok and name and name.split(".")[-1] in _UNDERFUNDED:
        # Underfunded senders fail before the runtime prices anything: ask a funded account.
        author = substrate.rpc_request("state_call", ["ReviveApi_block_author", "0x"])["result"]
        d = dry_run(substrate, account_id(substrate, author), code=code, dest=dest, data=data, value=value)
        p.priced_by_probe = True
        name = error_name(*d.module_error) if (d.module_error and error_name) else None
    if not d.ok:
        p.verdict, p.error = "error", name or (f"module {d.module_error}" if d.module_error else d.dispatch_error)
        return p
    if d.reverted:
        p.verdict, p.revert_data = "revert", "0x" + d.return_data.hex()
        return p

    weight = {"ref_time": d.weight_ref_time, "proof_size": d.weight_proof_size}
    limit = max(d.deposit, 0)
    if code is not None:
        call = substrate.compose_call("Revive", "instantiate_with_code", {
            "value": value, "weight_limit": weight, "storage_deposit_limit": limit,
            "code": "0x" + code.hex(), "data": "0x" + data.hex(), "salt": None})
    else:
        call = substrate.compose_call("Revive", "call", {
            "dest": dest, "value": value, "weight_limit": weight, "storage_deposit_limit": limit,
            "data": "0x" + data.hex()})
    p.fee = int(substrate.get_payment_info(call, Keypair(ss58_address=ss58))["partialFee"])
    # A probe's dry-run predicts the probe's contract address, not the sender's: don't show it.
    p.deposit, p.address = d.deposit, None if p.priced_by_probe else d.address
    need = p.cost + value
    p.verdict = ("insufficient" if p.priced_by_probe or p.balance < need
                 else "tight" if p.balance < int(need * HEADROOM) else "ok")
    return p

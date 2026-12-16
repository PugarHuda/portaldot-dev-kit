"""`pdk simulate` — preview a transfer's POT fee and feasibility before sending it.

The Portaldot runtime does not expose `system_dryRun`, so pdk estimates the
outcome from the real on-chain fee (`payment_queryInfo`) and the sender's real
balance — no transaction is submitted.
"""

from __future__ import annotations

import re

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from substrateinterface import Keypair

from pdk.config import DEFAULT_NODE_URL, V3_EVM_RPC
from pdk.core.chain import POT_DECIMALS, connect, free_balance, pot_to_plancks
from pdk.core.decoder import strip_control_chars

console = Console()


def predict_outcome(amount: float, fee: float, balance: float,
                    existential_deposit: float) -> tuple[bool, str]:
    """Predict whether a `transfer_keep_alive` of `amount` POT would succeed.

    Returns ``(feasible, likely_error)``. `likely_error` is "" when feasible.

    Critically models the keep-alive rule that the naive
    ``amount + fee <= balance`` check got wrong: `transfer_keep_alive`
    (what `pdk send` / this simulation uses) refuses to drop the sender
    below the existential deposit, so the real spendable headroom is
    ``balance - existential_deposit``, not the whole balance. Draining an
    account to exactly zero was previously predicted "likely SUCCEED"
    while the real call fails.

    Two distinct failure modes, with the RIGHT error name for each:
    - amount + fee genuinely exceeds the balance  -> Balances.InsufficientBalance
    - it fits, but would leave < ED behind         -> Balances.KeepAlive
      (the exact error transfer_keep_alive raises to protect the account)
    """
    total = amount + fee
    if total > balance:
        return False, "Balances.InsufficientBalance"
    if balance - total < existential_deposit:
        return False, "Balances.KeepAlive"
    return True, ""


def run(
    amount: float = typer.Option(1.0, "--amount", help="POT to simulate transferring (Alice → Bob)."),
    node: str = typer.Option(None, "--node", help="Portaldot node WS endpoint or alias (mainnet/testnet/local). "
                             "With --deploy/--call it dry-runs through the node's ReviveApi instead of the eth-rpc."),
    ai: bool = typer.Option(False, "--ai", help="Force the AI fee breakdown even when no key is set (prints the setup hint)."),
    no_ai: bool = typer.Option(False, "--no-ai", help="Skip the AI fee breakdown even if PDK_AI_KEY is set."),
    deploy: str = typer.Option(None, "--deploy", help="V3 EVM: dry-run deploying this artifact (Foundry/Hardhat JSON or hex file)."),
    call: str = typer.Option(None, "--call", help="V3 EVM: dry-run a call to this contract address (with --data)."),
    data: str = typer.Option("", "--data", help="Calldata for --call, or ABI-encoded constructor args appended to --deploy."),
    value: str = typer.Option("0", "--value", help="POT sent with the EVM tx (msg.value)."),
    sender: str = typer.Option(None, "--from", help="EVM sender address (0x…) whose balance pays the gas."),
    rpc_url: str = typer.Option(V3_EVM_RPC, "--rpc", help="Portaldot V3 eth-rpc endpoint."),
    abi: str = typer.Option(None, "--abi", help="ABI/artifact to name custom errors (defaults to the --deploy artifact)."),
    as_json: bool = typer.Option(False, "--json", help="EVM mode: print the prediction as JSON."),
    exit_code: bool = typer.Option(False, "--exit-code", help="EVM mode: exit 2 when the tx is predicted to fail."),
) -> None:
    """Estimate a transfer's POT fee and whether it would succeed — without sending it.

    With --deploy or --call it dry-runs a Solidity tx on Portaldot V3 instead: gas, cost,
    a decoded revert, and whether the sender can pay (the pool's opaque 1010 otherwise).
    """
    if deploy or call:
        _simulate_evm(deploy=deploy, call=call, data=data, value=value, sender=sender, rpc_url=rpc_url,
                      abi=abi, as_json=as_json, exit_code=exit_code, node=node)
        return
    node = node or DEFAULT_NODE_URL
    if amount < 0:
        console.print("[red]Amount must be non-negative.[/red]")
        raise typer.Exit(code=1)

    try:
        substrate = connect(node)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Cannot reach a Portaldot node at {node}[/red]")
        console.print(f"[dim]{exc}[/dim]")
        console.print("Start a node with [bold]pdk up[/bold] (run the node in WSL on Windows; pdk itself runs natively).")
        raise typer.Exit(code=1)

    alice = Keypair.create_from_uri("//Alice")
    bob = Keypair.create_from_uri("//Bob")
    try:
        value = pot_to_plancks(amount)
        call = substrate.compose_call(
            call_module="Balances", call_function="transfer_keep_alive",
            call_params={"dest": bob.ss58_address, "value": value},
        )
        info = substrate.get_payment_info(call=call, keypair=alice)
        fee = info["partialFee"] / 10**POT_DECIMALS
        balance = free_balance(substrate, alice.ss58_address)
        # transfer_keep_alive enforces the existential deposit; fold it into
        # the prediction so we don't call a balance-draining transfer "SUCCEED".
        ed_raw = substrate.get_constant("Balances", "ExistentialDeposit")
        existential_deposit = int(ed_raw.value) / 10**POT_DECIMALS if ed_raw is not None else 0.0
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Could not estimate the transfer: {exc}[/red]")
        raise typer.Exit(code=1)
    feasible, likely_error = predict_outcome(amount, fee, balance, existential_deposit)

    table = Table(title="pdk simulate — transfer preview (not submitted)", show_header=False)
    table.add_row("From", "Alice → Bob")
    table.add_row("Amount", f"{amount:,.4f} POT")
    table.add_row("Estimated fee", f"{fee:.6f} POT")
    table.add_row("Weight", str(info.get("weight")))
    table.add_row("Sender balance", f"{balance:,.4f} POT")
    table.add_row("Existential deposit", f"{existential_deposit:.6f} POT")
    table.add_row(
        "Prediction",
        "[green]likely SUCCEED[/green]" if feasible
        else f"[red]would FAIL — {likely_error}[/red]",
    )
    console.print(table)
    console.print("[dim]Nothing was submitted. Outcome is estimated from the real fee + balance "
                  "(this runtime has no system_dryRun).[/dim]")
    if _should_run_ai(ai, no_ai):
        _ai_fee_breakdown(amount=amount, fee=fee, weight=info.get("weight"), explicit=ai)


def _should_run_ai(ai_flag: bool, no_ai_flag: bool) -> bool:
    if no_ai_flag:
        return False
    if ai_flag:
        return True
    from pdk.core.ai import ai_available
    return ai_available()


def _ai_fee_breakdown(*, amount: float, fee: float, weight, explicit: bool) -> None:
    """Ask the LLM to explain the fee components in plain language. Always
    labelled "AI-suggested"; the table above is the source of truth."""
    from pdk.core.ai import ai_available, ai_complete

    if not ai_available():
        if explicit:
            console.print("[dim]--ai needs PDK_AI_KEY (a free OpenRouter key) - set it to enable AI explanations.[/dim]")
        return
    console.print("[dim]asking AI to break down the fee ...[/dim]")
    system = (
        "You are a Substrate runtime engineer. Explain a transaction's POT fee "
        "to a developer. Use the structure: BASE FEE, LENGTH FEE, WEIGHT FEE, "
        "TIP (if any). One short sentence per component. Then one closing line "
        "on whether this fee is typical. Be terse, never invent numbers."
    )
    user = (
        f"Portaldot transfer simulation. Amount: {amount} POT. Estimated total "
        f"fee: {fee:.6f} POT. Reported weight: {weight}. Pallet: Balances. "
        "Call: transfer_keep_alive. Break this fee down."
    )
    text = ai_complete(system, user, max_tokens=240)
    if not text:
        console.print("[yellow]AI breakdown unavailable right now.[/yellow]")
        return
    # LLM-generated text — even though this prompt only feeds numeric
    # amount/fee/weight, not chain-sourced free text, an LLM's raw output
    # is never something to trust blindly for terminal-safe characters.
    # Same escape()/strip_control_chars() treatment as every other
    # chain-adjacent render site this sweep covered.
    console.print(Panel(escape(strip_control_chars(text)), title="AI-suggested fee breakdown - UNVERIFIED",
                        border_style="yellow"))


def _simulate_evm(*, deploy, call, data, value, sender, rpc_url, abi, as_json, exit_code, node=None) -> None:
    import json
    from decimal import Decimal, InvalidOperation

    from pdk.core import evm

    def fail(msg: str) -> None:
        console.print(f"[red]{msg}[/red]")
        raise typer.Exit(code=1)

    if deploy and call:
        fail("Use --deploy or --call, not both.")
    if not sender or (not node and not re.fullmatch(r"0x[0-9a-fA-F]{40}", sender)):
        fail("--from needs the sender's EVM address (0x + 40 hex): its balance decides the 1010 check."
             + ("" if node else " With --node an SS58 address works too."))
    if call and not re.fullmatch(r"0x[0-9a-fA-F]{40}", call):
        fail("--call needs a contract address (0x + 40 hex).")
    if data and not re.fullmatch(r"(0x)?([0-9a-fA-F]{2})*", data):
        fail("--data must be hex.")
    try:
        wei = int(Decimal(value) * 10**evm.EVM_DECIMALS)
    except InvalidOperation:
        fail(f"--value must be a number of POT, got {value!r}.")
    if wei < 0:
        fail("--value must be non-negative.")
    extra = data.removeprefix("0x")
    try:
        payload = (evm.load_bytecode(deploy) + extra) if deploy else "0x" + extra
        known = evm.selectors_from_abi(abi or deploy) if (abi or deploy) else {}
    except (OSError, ValueError) as exc:
        fail(str(exc))
    if node:
        _simulate_node(node=node, deploy=deploy, call=call, payload=payload, value=value, sender=sender,
                       known=known, as_json=as_json, exit_code=exit_code)
        return
    try:
        p = evm.preflight(rpc_url, sender, payload, to=call, value=wei, known=known)
    except Exception as exc:  # noqa: BLE001 — network / RPC down
        fail(f"Could not reach the eth-rpc at {rpc_url}: {exc}")

    unit = 10**evm.EVM_DECIMALS
    fails = p.verdict in ("insufficient", "revert", "error")
    if as_json:
        print(json.dumps({
            "mode": "deploy" if deploy else "call", "from": p.sender, "to": p.to, "verdict": p.verdict,
            "willFail": fails, "gas": p.gas, "gasPrice": p.price, "costPot": p.cost / unit if p.cost is not None else None,
            "balancePot": p.balance / unit, "valuePot": p.value / unit, "error": p.error, "reason": p.reason,
            "rawRevert": p.raw_revert, "rpcError": p.rpc_error,
            "kbKey": "txpool.InvalidTransaction" if p.verdict == "insufficient" else None,
        }))
    else:
        t = Table(title=f"pdk simulate --{'deploy' if deploy else 'call'} — V3 EVM preview (not submitted)", show_header=False)
        t.add_row("From", p.sender)
        t.add_row("To", p.to or "(new contract)")
        if p.value:
            t.add_row("Value", f"{p.value / unit:,.6f} POT")
        t.add_row("Sender balance", f"{p.balance / unit:,.6f} POT")
        if p.cost is not None:
            t.add_row("Estimated gas", f"{p.gas:,} × {p.price} wei")
            t.add_row("Estimated cost", f"{p.cost / unit:,.6f} POT")
        verdicts = {
            "ok": "[green]likely SUCCEED[/green]",
            "tight": f"[yellow]likely SUCCEED, but under {evm.HEADROOM:.0%} headroom — a gas-price tick can flip it to 1010[/yellow]",
            "insufficient": "[red]would FAIL — the pool rejects it as 1010 Invalid Transaction (balance < gas × price + value)[/red]",
            "revert": f"[red]would REVERT — {escape(p.error or 'no revert data')}[/red]",
            "error": f"[red]rejected by the node — {escape(p.rpc_error or '')}[/red]",
        }
        t.add_row("Prediction", verdicts[p.verdict])
        console.print(t)
        if p.reason and p.reason != p.error:
            console.print(f"[dim]reason:[/dim] {escape(p.reason)}")
        if p.verdict == "insufficient":
            if p.cost is not None:
                need = (p.cost * evm.HEADROOM + p.value - p.balance) / unit
                console.print(f"Top up ~{need:,.4f} POT.")
            console.print("See [bold]pdk explain txpool.InvalidTransaction[/bold].")
        if deploy and p.cost is not None:
            console.print("[dim]Code is stored once per hash: redeploying identical bytecode skips the code deposit, "
                          "so a fresh build costs more than a redeploy.[/dim]")
        console.print("[dim]Nothing was submitted (eth_estimateGas dry-run + balance check).[/dim]")
    if exit_code and fails:
        raise typer.Exit(code=2)


def _simulate_node(*, node, deploy, call, payload, value, sender, known, as_json, exit_code) -> None:
    """--deploy/--call via the node's ReviveApi: works on Mainnet V3, which has no eth-rpc."""
    import json
    from decimal import Decimal

    from pdk.core import evm, revive

    try:
        substrate = connect(node)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Cannot reach a Portaldot node at {escape(node)}: {escape(str(exc))}[/red]")
        raise typer.Exit(code=1)

    from pdk.core.knowledge import build_live_index

    # Not metadata.get_module_error(): it indexes variants by list position, but revive's error
    # variants carry explicit indices (ContractReverted is 26 at position 23), so it mis-names them.
    live = build_live_index(substrate)

    def error_name(pallet: int, err: int) -> str | None:
        return live.get(f"{pallet}.{err}")

    raw = bytes.fromhex(payload.removeprefix("0x"))
    native = int(Decimal(value) * 10**POT_DECIMALS)
    try:
        p = revive.preflight(substrate, sender, code=raw if deploy else None, dest=call,
                             data=b"" if deploy else raw, value=native, error_name=error_name)
    except Exception as exc:  # noqa: BLE001 — RPC / decoding failure
        console.print(f"[red]Dry-run through {escape(node)} failed: {escape(str(exc))}[/red]")
        raise typer.Exit(code=1)
    err = reason = None
    if p.verdict == "revert":
        err, reason, sel = evm.decode_revert(p.revert_data)
        if err is None and sel:
            err = known.get(sel) or evm.lookup_selectors([sel]).get(sel) or f"custom error {sel}"
    else:
        err = p.error
    unit = 10**POT_DECIMALS
    pot = lambda v: None if v is None else v / unit  # noqa: E731
    fails = p.verdict in ("insufficient", "revert", "error")
    kb_key = ("txpool.InvalidTransaction" if p.verdict == "insufficient" and not p.priced_by_probe
              else err.replace("Revive.", "revive.") if (p.verdict == "error" and err) else None)
    if as_json:
        print(json.dumps({
            "mode": "deploy" if deploy else "call", "path": "node", "node": node, "chain": str(substrate.chain),
            "from": sender, "to": call, "verdict": p.verdict, "willFail": fails,
            "feePot": pot(p.fee), "depositPot": pot(p.deposit), "costPot": pot(p.cost),
            "balancePot": pot(p.balance), "pricedByProbe": p.priced_by_probe, "address": p.address,
            "error": err, "reason": reason, "kbKey": kb_key}))
    else:
        t = Table(title=f"pdk simulate --{'deploy' if deploy else 'call'} — dry-run on {escape(str(substrate.chain))} "
                        "(ReviveApi, not submitted)", show_header=False)
        t.add_row("From", sender)
        t.add_row("To", call or (f"(new contract at {p.address})" if p.address else "(new contract)"))
        t.add_row("Sender balance", f"{p.balance / unit:,.6f} POT")
        if p.cost is not None:
            t.add_row("Fee", f"{p.fee / unit:,.6f} POT")
            t.add_row("Storage deposit", f"{p.deposit / unit:,.6f} POT" + (" (refund)" if p.deposit < 0 else ""))
            t.add_row("Total needed", f"{(p.cost + native) / unit:,.6f} POT")
        verdicts = {
            "ok": "[green]likely SUCCEED[/green]",
            "tight": "[yellow]likely SUCCEED, but under 10% headroom[/yellow]",
            "insufficient": "[red]would FAIL — the sender can't cover fee + storage deposit[/red]",
            "revert": f"[red]would REVERT — {escape(err or 'no revert data')}[/red]",
            "error": f"[red]would FAIL — {escape(err or 'dispatch error')}[/red]",
        }
        t.add_row("Prediction", verdicts[p.verdict])
        console.print(t)
        if reason and reason != err:
            console.print(f"[dim]reason:[/dim] {escape(reason)}")
        if p.priced_by_probe:
            console.print("[dim]The sender couldn't pay, so the price was taken from a funded account's dry-run.[/dim]")
        if p.verdict == "insufficient" and p.cost is not None:
            console.print(f"Top up ~{(p.cost * 1.1 + native - p.balance) / unit:,.4f} POT.")
        if kb_key and p.verdict == "error":
            console.print(f"See [bold]pdk explain {escape(kb_key)}[/bold].")
        console.print("[dim]Nothing was submitted (state_call ReviveApi dry-run + TransactionPayment fee).[/dim]")
    if exit_code and fails:
        raise typer.Exit(code=2)

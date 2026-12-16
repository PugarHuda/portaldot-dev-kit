"""`pdk debug` — FailLens: turn a cryptic failed transaction into a clear diagnosis."""

from __future__ import annotations

import json as jsonlib
import time

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from pdk.config import DEFAULT_NODE_URL, V3_EVM_RPC
from pdk.core.chain import connect, submit_valid_demo_transfer, trigger_demo_failure
from pdk.core.decoder import (
    DecodedError,
    decode_receipt,
    failed_receipts_in_block,
    find_receipt,
    strip_control_chars,
)
from pdk.core.events import receipt_succeeded
from pdk.core.knowledge import FixSuggestion, load_knowledge, lookup_fix

console = Console()


def run(
    tx_hash: str = typer.Argument(None, help="Hash of the failed transaction to diagnose."),
    node: str = typer.Option(DEFAULT_NODE_URL, "--node", help="Portaldot node WS endpoint."),
    demo: bool = typer.Option(False, "--demo", help="Trigger a failing transaction, then diagnose it."),
    watch: bool = typer.Option(False, "--watch", help="Live mode: decode every failed transaction as it lands."),
    json_out: bool = typer.Option(False, "--json", help="Emit the diagnosis as JSON (for scripts/CI)."),
    exit_code: bool = typer.Option(False, "--exit-code", help="Exit non-zero (2) when a failure is decoded — for CI pipeline gating."),
    fix: bool = typer.Option(False, "--fix", help="After diagnosing, apply a remediation (with --demo) or suggest one."),
    ai: bool = typer.Option(False, "--ai", help="Force the AI diagnosis even if key auto-detection fails (mostly: print the 'set PDK_AI_KEY' hint when missing)."),
    no_ai: bool = typer.Option(False, "--no-ai", help="Skip the AI diagnosis even if PDK_AI_KEY is set."),
    evm: bool = typer.Option(False, "--evm", help="The hash is an Ethereum tx (Solidity on V3): trace it via the eth-rpc."),
    rpc: str = typer.Option(V3_EVM_RPC, "--rpc", help="EVM JSON-RPC used with --evm (default: the V3 testnet)."),
    abi: str = typer.Option(None, "--abi", help="ABI or Foundry/Hardhat artifact JSON, to name your own custom errors offline."),
    offline: bool = typer.Option(False, "--offline", help="With --evm: don't query the public signature database."),
    broadcast: str = typer.Option(None, "--broadcast", help="Foundry run-latest.json (or a broadcast/ folder): decode every failed tx of a `forge script` run."),
) -> None:
    """Diagnose a failed Portaldot transaction.

    Three modes: a single tx hash, `--demo` (submits its own failing tx, paying
    POT gas), or `--watch` (a live monitor that decodes failures as they happen).

    With `--json --exit-code`, pdk becomes a CI citizen: pipe a tx hash in, gate
    the build on the result.
    """
    if broadcast:
        _debug_broadcast(broadcast, rpc, abi, offline, json_out, exit_code)
        return
    if not (demo or watch) and not tx_hash:
        raise _fail(json_out, "Provide a transaction hash, or use --demo / --watch.")

    if evm:
        _debug_evm(tx_hash, rpc, abi, offline, json_out, exit_code)
        return

    try:
        substrate = connect(node)
    except Exception as exc:  # noqa: BLE001 — surface any connection failure plainly
        raise _fail(
            json_out,
            f"Cannot reach a Portaldot node at {node}",
            detail=str(exc),
            hint="Start a node with pdk up (run the node in WSL on Windows; pdk itself runs natively).",
        )

    if watch:
        _watch(substrate, json_out)
        return

    if demo:
        receipt = trigger_demo_failure(substrate)
        tx_hash = receipt.extrinsic_hash
        if not json_out:
            console.print(f"[dim]demo: submitted failing tx {tx_hash}[/dim]")
    else:
        receipt = find_receipt(substrate, tx_hash)
        if receipt is None:
            raise _fail(
                json_out,
                f"No transaction {tx_hash} found in recent blocks.",
                detail="FailLens scans only recent blocks — an older tx may be out of range.",
                tx=str(tx_hash),
                severity="yellow",
            )

    decoded = decode_receipt(receipt, substrate)
    if decoded is None:
        if json_out:
            typer.echo(jsonlib.dumps({"tx": str(tx_hash), "success": True}))
        else:
            console.print("[green]That transaction succeeded — nothing to debug.[/green]")
        return

    suggestion = lookup_fix(decoded, load_knowledge())
    _emit(str(tx_hash), decoded, suggestion, json_out)
    if _should_run_ai(ai, no_ai, json_out):
        _ai_section(_resolve_pallet(decoded, suggestion), decoded.name, decoded.docs,
                    explicit=ai)
    if fix:
        _remediate(substrate, demo, decoded, json_out)
    if exit_code:
        # A failure was decoded — signal it so CI pipelines can gate on the result.
        raise typer.Exit(code=2)


HUB_URL = "https://faillens.vercel.app"  # FailLens: own repo + deploy, github.com/PugarHuda/faillens


def _debug_evm(tx_hash: str, rpc_url: str, abi: str | None, offline: bool, json_out: bool, exit_code: bool) -> None:
    from pdk.core import evm

    try:
        known = evm.selectors_from_abi(abi) if abi else None
        d = evm.diagnose(rpc_url, tx_hash, offline=offline, known=known)
    except Exception as exc:  # noqa: BLE001
        raise _fail(json_out, f"EVM trace failed via {rpc_url}", detail=str(exc),
                    hint="Check the RPC URL (--rpc) and that the hash is an Ethereum tx hash.")
    if d is None:
        raise _fail(json_out, f"No EVM transaction {tx_hash} on {rpc_url}.",
                    hint="If this is a Substrate extrinsic hash, drop --evm.", severity="yellow")

    # A KB entry whose error name matches (e.g. revive.StorageDepositNotEnoughFunds).
    kb_key, kb = None, None
    if d.kb_hint:
        for k, v in load_knowledge().items():
            if k.split(".")[-1] == d.kb_hint:
                kb_key, kb = k, v
                break
    from urllib.parse import urlencode

    hub = f"{HUB_URL}?{urlencode({'tx': tx_hash, 'note': d.error or d.trace_error or ''})}"

    if json_out:
        out = {**d.__dict__, "kbKey": kb_key, "fix": kb, "askUrl": None if (d.success or kb) else hub}
        typer.echo(jsonlib.dumps(out))
    elif d.success:
        console.print(f"[green]That EVM transaction succeeded[/green]"
                      f"{' — ' + escape(d.function) if d.function else ''}. Nothing to debug.")
    else:
        lines = [
            f"[bold]Called[/bold]   {escape(d.function or 'unknown function')} on {escape(str(d.to))}",
            f"[bold]Failed[/bold]   [red]{escape(d.error or d.trace_error or 'reverted without data')}[/red]",
        ]
        if d.reason:
            lines.append(f"[bold]Meaning[/bold]  {escape(d.reason)}")
        if len(d.path) > 1:
            lines.append(f"[bold]Where[/bold]    {escape(' → '.join(d.path))}")
        if kb:
            lines.append(f"\n[bold green]Fix[/bold green] ({kb_key}): {escape(kb.get('summary', ''))}")
            lines += [f"  {i}. {escape(step)}" for i, step in enumerate(kb.get("steps", []), 1)]
        elif d.error and d.error.startswith("custom error 0x"):
            lines.append("\n[dim]Unknown selector: pass your contract's ABI with --abi out/Contract.sol/Contract.json[/dim]")
        if not kb:
            lines.append(f"\n[dim]No curated fix. Ask the community (bounty optional):[/dim] {escape(hub)}")
        console.print(Panel("\n".join(lines), title=f"FailLens · EVM tx {tx_hash[:10]}…", border_style="red"))
    if exit_code and not d.success:
        raise typer.Exit(code=2)


def _debug_broadcast(path: str, rpc_url: str, abi: str | None, offline: bool, json_out: bool, exit_code: bool) -> None:
    from pdk.core import evm

    try:
        txs = evm.broadcast_txs(path)
    except (OSError, ValueError) as exc:
        raise _fail(json_out, f"Cannot read Foundry broadcast {path}", detail=str(exc),
                    hint="Point --broadcast at broadcast/<Script>.s.sol/<chainId>/run-latest.json or the broadcast/ folder.")
    known = evm.project_selectors(path)
    if abi:
        known.update(evm.selectors_from_abi(abi))
    bad = [t for t in txs if t["status"] != "ok"]
    for t in bad:
        if t["status"] == "reverted":
            try:
                d = evm.diagnose(rpc_url, t["hash"], offline=offline, known=known)
                if d:
                    t.update(function=d.function or t["function"], error=d.error or d.trace_error, reason=d.reason)
            except Exception as exc:  # noqa: BLE001 — keep going: one bad trace shouldn't hide the rest
                t["error"] = f"trace failed: {exc}"
        else:
            try:
                t["error"] = evm.unmined_cause(rpc_url, t["raw"])
            except Exception as exc:  # noqa: BLE001
                t["error"] = f"never mined (dry-run failed: {exc})"
    if json_out:
        typer.echo(jsonlib.dumps({"total": len(txs), "failed": len(bad), "txs": txs}))
    else:
        console.print(f"[bold]{len(txs)}[/bold] tx in the broadcast, "
                      f"{'[green]all succeeded[/green]' if not bad else f'[red]{len(bad)} failed[/red]'}.")
        for t in bad:
            what = t.get("function") or (f"deploy {t['contract']}" if t["type"] == "CREATE" else t["contract"]) or "tx"
            console.print(f"\n[red]✗[/red] {escape(str(what))}  [dim]{escape(t['hash'] or '(never sent: no hash)')}[/dim]")
            console.print(f"  [red]{escape(str(t.get('error')))}[/red]")
            if t.get("reason") and t["reason"] != t.get("error"):
                console.print(f"  {escape(t['reason'])}")
            hint = (f"pdk debug {t['hash']} --evm" if t["status"] == "reverted"
                    else "forge script … --skip-simulation" if "--skip-simulation" in str(t.get("error"))
                    else "pdk simulate --deploy/--call … --from <sender>  (checks the balance first)")
            console.print(f"  [dim]next:[/dim] {escape(hint)}")
    if exit_code and bad:
        raise typer.Exit(code=2)


def _fail(json_out: bool, message: str, *, detail: str = "", hint: str = "",
          tx: str | None = None, severity: str = "red") -> "typer.Exit":
    """Emit an error and exit 1 — as a JSON object under --json, as Rich text
    otherwise. Keeps `pdk debug --json` a real CI citizen: EVERY exit path
    yields parseable JSON, so a consumer can `jq .error` without hitting
    human-readable text on the not-found / bad-input / unreachable branches.
    Raises typer.Exit; the return annotation is only to satisfy callers that
    write `raise _fail(...)` for clarity (it always raises)."""
    if json_out:
        payload: dict = {"error": message}
        if detail:
            payload["detail"] = detail
        if tx is not None:
            payload["tx"] = tx
        typer.echo(jsonlib.dumps(payload))
    else:
        console.print(f"[{severity}]{message}[/{severity}]")
        if detail:
            console.print(f"[dim]{detail}[/dim]")
        if hint:
            console.print(hint)
    raise typer.Exit(code=1)


def _should_run_ai(ai_flag: bool, no_ai_flag: bool, json_out: bool) -> bool:
    """AI auto-runs whenever a key is set. `--no-ai` is the off-switch;
    `--ai` is still accepted as an explicit opt-in (which surfaces the setup
    hint when no key is configured). JSON output never includes the AI panel."""
    if json_out or no_ai_flag:
        return False
    if ai_flag:
        return True
    from pdk.core.ai import ai_available
    return ai_available()


def _ai_section(pallet: str, name: str, docs: str, *, explicit: bool = False) -> bool:
    """Print an AI-suggested diagnosis (clearly labelled unverified). Never raises;
    returns False on missing key / failed call. ``explicit`` means the user passed
    --ai so the missing-key hint is shown; otherwise we stay silent (auto-mode)."""
    from pdk.core.ai import ai_available, ai_diagnose

    if not ai_available():
        if explicit:
            console.print("[dim]--ai needs PDK_AI_KEY (e.g. a free OpenRouter key) to enable AI diagnosis.[/dim]")
        return False
    console.print("[dim]asking AI (grounded in chain metadata) …[/dim]")
    result = ai_diagnose(pallet, name, docs)
    if not result:
        console.print("[yellow]AI diagnosis unavailable right now.[/yellow]")
        return False
    # `result` is LLM output generated FROM `docs` (chain-sourced free
    # text, no syntax constraint) — a prompt-injected or simply
    # context-echoing model could reproduce embedded markup/escape
    # sequences verbatim in its own response. Same treatment as every
    # other render site this sweep covered.
    console.print(Panel(escape(strip_control_chars(result)), title="AI-suggested — UNVERIFIED (not a curated KB entry)",
                        border_style="yellow"))
    return True


def _remediate(substrate, demo: bool, decoded: DecodedError, json_out: bool) -> None:
    """`--fix`: for the demo, submit the corrected transaction and show it succeed;
    otherwise print a concrete, runnable remediation for the decoded error."""
    if json_out:
        return
    console.print()
    if demo:
        console.print("[bold]Applying fix[/bold] — the demo transfer exceeded the balance; "
                      "retrying with a valid amount …")
        try:
            receipt = submit_valid_demo_transfer(substrate)
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Fix attempt failed: {str(exc)[:90]}[/red]")
            return
        if receipt_succeeded(substrate, receipt):
            console.print(f"[green]✓ Fixed[/green] — the corrected transfer succeeded. "
                          f"tx: {receipt.extrinsic_hash}")
        else:
            console.print("[yellow]The corrected transfer still failed — run pdk debug on its hash.[/yellow]")
        return
    # Real tx: suggest, don't auto-execute (we can't know the user's intent).
    if decoded.name == "InsufficientBalance":
        console.print("[bold]Suggested fix[/bold] — lower the amount, or fund the sender:")
        console.print("  [dim]pdk send <dest> --amount <smaller>[/dim]   ·   fund: "
                      "[dim]pdk send //Alice --amount <n>[/dim]")
    else:
        console.print(f"[dim]No automated remediation for {decoded.name} — follow the fix steps above.[/dim]")


def _watch(substrate, json_out: bool) -> None:
    """Poll for new blocks and diagnose every failed extrinsic as it appears."""
    kb = load_knowledge()
    last = substrate.get_block_number(substrate.get_chain_head())
    if not json_out:
        console.print(f"[dim]FailLens watching from block #{last} — Ctrl+C to stop.[/dim]")
    try:
        while True:
            head_num = substrate.get_block_number(substrate.get_chain_head())
            for number in range(last + 1, head_num + 1):
                block_hash = substrate.get_block_hash(number)
                for receipt in failed_receipts_in_block(substrate, block_hash):
                    decoded = decode_receipt(receipt, substrate)
                    if decoded is None:
                        continue
                    fix = lookup_fix(decoded, kb)
                    _emit(str(receipt.extrinsic_hash), decoded, fix, json_out)
            last = head_num
            time.sleep(2)
    except KeyboardInterrupt:
        if not json_out:
            console.print("\n[dim]stopped.[/dim]")


def _resolve_pallet(decoded: DecodedError, fix: FixSuggestion) -> str:
    """Recover the real pallet name.

    error_message reports a generic "Module" type for pallet errors, so prefer
    the pallet from the matched knowledge-base key when one is available.
    """
    return fix.matched_key.split(".")[0].title() if fix.matched_key else decoded.pallet


def _emit(tx_hash: str, decoded: DecodedError, fix: FixSuggestion, json_out: bool) -> None:
    """Render the diagnosis as a Rich panel, or as one JSON line when --json."""
    if json_out:
        typer.echo(
            jsonlib.dumps(
                {
                    "tx": tx_hash,
                    "pallet": _resolve_pallet(decoded, fix),
                    "error": decoded.name,
                    "known": fix.known,
                    "summary": fix.summary,
                    "fix": fix.steps,
                }
            )
        )
        return
    _render(tx_hash, decoded, fix)


def _render(tx_hash: str, decoded: DecodedError, fix: FixSuggestion) -> None:
    """Print the diagnosis: error -> explanation -> fix steps."""
    called = f"  [dim]· {escape(decoded.extrinsic_call)}[/dim]" if decoded.extrinsic_call else ""
    confidence = "" if fix.known else "  [yellow](no curated entry — metadata fallback)[/yellow]"
    pallet = _resolve_pallet(decoded, fix)
    error_label = (
        f"{pallet}.{decoded.name}"
        if pallet and pallet not in ("Module", "Unknown")
        else decoded.name
    )

    # `fix.summary` can be the raw runtime doc comment (knowledge.py's
    # tier-3 metadata fallback, which fires for any error outside the
    # curated KB). Doc comments are free-form text with no syntax
    # restriction — a malicious/compromised chain could embed Rich
    # markup (including a real clickable `[link=...]`) that would
    # otherwise render inside pdk's own trusted-looking Panel. escape()
    # neutralizes untrusted chain text while leaving pdk's own styling
    # tags (written directly in this f-string) intact.
    body = (
        f"[bold red]✗ {escape(error_label)}[/bold red]{called}\n\n"
        f"[bold]What happened[/bold]{confidence}\n{escape(fix.summary)}\n\n"
        f"[bold]How to fix[/bold]\n"
        + "\n".join(f"  {i}. {escape(step)}" for i, step in enumerate(fix.steps, 1))
    )
    console.print(
        Panel(
            body,
            title=f"FailLens — {tx_hash[:18]}…",
            border_style="red" if fix.known else "yellow",
        )
    )

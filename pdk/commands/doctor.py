"""`pdk doctor` — check node version, environment health, and chain liveness."""

from __future__ import annotations

import json as jsonlib
import time

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from pdk.config import DEFAULT_NODE_URL, EXPLORER_URL, EXPLORERS, V3_EVM_CHAIN_ID, V3_EVM_RPC, V3_TESTNET_CHAIN
from pdk.core.chain import connect, resolve_node_url
from pdk.core.decoder import strip_control_chars

console = Console()


def contracts_note(chain: str, pallet_names: list[str]) -> str:
    """What a builder can deploy on this runtime, in one line."""
    if "Revive" in pallet_names:
        if chain == V3_TESTNET_CHAIN:
            how = (f"deploy [bold]Solidity[/bold] with Foundry/Hardhat/Remix via the EVM RPC {V3_EVM_RPC} "
                   f"(chain ID {V3_EVM_CHAIN_ID})")
        else:
            # No public eth-rpc for this chain (Mainnet V3): revive extrinsics still work.
            how = ("deploy [bold]Solidity[/bold] via revive extrinsics (no public EVM RPC yet); "
                   "price it first with [bold]pdk simulate --deploy … --node <this node>[/bold]")
        return f"pallet-revive (PolkaVM) — {how}; call [bold]revive.map_account[/bold] once first"
    if "Contracts" in pallet_names:
        return (
            "pallet-contracts, API v5 — supports [bold]ink! 3.x only[/bold] (ink! 4.x+ will not deploy)"
        )
    return "none — use native pallets (Assets, Uniques), not smart contracts"


def run(
    node: str = typer.Option(DEFAULT_NODE_URL, "--node", help="Portaldot node WS endpoint."),
    liveness: bool = typer.Option(
        True, "--liveness/--no-liveness", help="Check that the chain is producing blocks (waits ~7s)."
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit health as JSON (for CI/scripts)."),
) -> None:
    """Report node version, runtime info, ink! compatibility, and chain liveness."""
    try:
        substrate = connect(node)
        substrate.init_runtime()  # load runtime + metadata (lazy by default)
    except Exception as exc:  # noqa: BLE001 — surface any connection failure plainly
        if json_out:
            typer.echo(jsonlib.dumps({"error": f"Cannot reach a Portaldot node at {node}", "detail": str(exc)}))
        else:
            console.print(f"[red]Cannot reach a Portaldot node at {node}[/red]")
            console.print(f"[dim]{exc}[/dim]")
            console.print("Start a node with [bold]pdk up[/bold] (run the node in WSL on Windows; pdk itself runs natively).")
        raise typer.Exit(code=1)

    pallet_names = [str(pallet.name) for pallet in substrate.metadata.pallets]
    has_contracts = "Contracts" in pallet_names
    spec_name = ""
    try:
        rv = substrate.rpc_request("state_getRuntimeVersion", []).get("result") or {}
        spec_name = str(rv.get("specName", ""))
    except Exception:  # noqa: BLE001 — best-effort; rows fall back to generic text
        pass

    if json_out:
        # Shape matches pdk-ts's `doctor --json` so a script can consume
        # either CLI interchangeably (same field names: nodeName,
        # nodeVersion, specName, specVersion, palletCount).
        node_name = node_version = ""
        try:
            node_name = str(substrate.rpc_request("system_name", []).get("result", ""))
            node_version = str(substrate.rpc_request("system_version", []).get("result", ""))
        except Exception:  # noqa: BLE001 — best-effort enrichment; core fields below still emit
            pass
        report = {
            "endpoint": resolve_node_url(node),
            "chain": str(substrate.chain or "unknown"),
            "nodeName": node_name,
            "nodeVersion": node_version,
            "specName": spec_name,
            "specVersion": int(substrate.runtime_version) if substrate.runtime_version is not None else 0,
            "palletCount": len(pallet_names),
            "contractsPresent": has_contracts,
            "revivePresent": "Revive" in pallet_names,
        }
        if liveness:
            first = substrate.get_block_number(substrate.get_chain_head())
            time.sleep(7)
            second = substrate.get_block_number(substrate.get_chain_head())
            report["liveness"] = {"checked": True, "producing": second > first, "blockBefore": first, "blockAfter": second}
        typer.echo(jsonlib.dumps(report))
        stalled = liveness and not report["liveness"]["producing"]
        raise typer.Exit(code=1 if stalled else 0)
    table = Table(title="pdk doctor — Portaldot node health", show_header=False)
    table.add_row("Endpoint", resolve_node_url(node))
    # `substrate.chain` is the node's self-reported display name via the
    # system_chain RPC — free text set in whatever chain spec the node
    # operator configured, with no identifier-syntax constraint at all
    # (unlike a pallet/error name). A malicious/misconfigured node needs
    # no transaction, no compromise — just its own RPC response — to put
    # markup or a raw terminal escape sequence in front of every `pdk
    # doctor --node <that-endpoint>` user.
    table.add_row("Chain", escape(strip_control_chars(str(substrate.chain or "unknown"))))
    table.add_row("Runtime version", escape(strip_control_chars(str(substrate.runtime_version))))
    table.add_row("Pallets", str(len(pallet_names)))

    chain = str(substrate.chain or "")
    table.add_row("Contracts", contracts_note(chain, pallet_names))
    table.add_row("Explorer", EXPLORERS.get(chain, EXPLORER_URL))
    # AI status row - lets users see at a glance whether AI auto-on will trigger
    # on debug/explain/simulate/report. Computed locally; never hits the network.
    from pdk.core.ai import ai_status
    ai = ai_status()
    if ai["configured"]:
        table.add_row("AI (optional)",
                      f"[green]configured[/green] - {ai['key_preview']} via {ai['model']} "
                      f"(auto-runs on debug/explain/simulate/report)")
    else:
        table.add_row("AI (optional)",
                      "not configured - run [bold]pdk ai-setup[/bold] to enable")
    console.print(table)

    if liveness:
        first = substrate.get_block_number(substrate.get_chain_head())
        time.sleep(7)  # longer than one 6s block, so a healthy chain advances
        second = substrate.get_block_number(substrate.get_chain_head())
        if second > first:
            console.print(f"[green]✓ chain is producing blocks[/green] (#{first} → #{second})")
        else:
            console.print(f"[red]⚠ chain is stalled at #{first} — no new blocks are being produced.[/red]")
            console.print("[dim]A dev chain DB can wedge (BABE 'Unexpected epoch change'). Reset it:[/dim]")
            console.print("[dim]  portaldot_dev purge-chain --dev -y   # then restart the node[/dim]")
            raise typer.Exit(code=1)

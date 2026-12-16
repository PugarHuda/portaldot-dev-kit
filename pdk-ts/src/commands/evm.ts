/**
 * `pdk-ts debug <0x…> --evm` and `pdk-ts simulate --deploy/--call`: Solidity on Portaldot V3.
 * Same output contract as Python's `pdk debug --evm` / `pdk simulate --deploy` (JSON keys match).
 */

import pc from 'picocolors';
import {
  diagnose,
  formatPot,
  loadBytecode,
  potToWei,
  preflight,
  selectorsFromAbi,
  V3_EVM_RPC,
} from '../core/evm.js';
import {resolveByName} from './explain.js';

const FAILLENS_URL = 'https://faillens.vercel.app';
const ADDRESS = /^0x[0-9a-fA-F]{40}$/;

function fail(json: boolean | undefined, msg: string): never {
  if (json) console.log(JSON.stringify({error: msg}));
  else console.error(pc.red(`\n  ✗ ${msg}\n`));
  process.exit(1);
}

export interface EvmDebugOptions {
  rpc?: string;
  abi?: string;
  offline?: boolean;
  json?: boolean;
  exitCode?: boolean;
}

export async function debugEvm(txHash: string, opts: EvmDebugOptions): Promise<void> {
  const url = opts.rpc ?? V3_EVM_RPC;
  let d: Awaited<ReturnType<typeof diagnose>>;
  try {
    d = await diagnose(url, txHash, {known: opts.abi ? selectorsFromAbi(opts.abi) : undefined, offline: opts.offline});
  } catch (e) {
    fail(opts.json, `EVM trace failed via ${url}: ${(e as Error).message}`);
  }
  if (!d) fail(opts.json, `No EVM transaction ${txHash} on ${url}. If it's a Substrate extrinsic, drop --evm.`);
  const kb = d.kbHint ? resolveByName(d.kbHint) : null;
  const ask = `${FAILLENS_URL}?${new URLSearchParams({tx: txHash, note: d.error ?? d.traceError ?? ''})}`;
  if (opts.json) {
    console.log(JSON.stringify({...d, kbKey: kb?.key ?? null, fix: kb ? {summary: kb.summary, steps: kb.steps} : null,
      askUrl: d.success || kb ? null : ask}));
  } else if (d.success) {
    console.log(pc.green(`\n  ✓ that EVM transaction succeeded${d.function ? ` — ${d.function}` : ''}. Nothing to debug.\n`));
  } else {
    console.log();
    console.log(`  ${pc.bold('Called')}   ${d.function ?? 'unknown function'} on ${d.to}`);
    console.log(`  ${pc.bold('Failed')}   ${pc.red(d.error ?? d.traceError ?? 'reverted without data')}`);
    if (d.reason) console.log(`  ${pc.bold('Meaning')}  ${d.reason}`);
    if (d.path.length > 1) console.log(`  ${pc.bold('Where')}    ${d.path.join(' → ')}`);
    if (kb) {
      console.log(`\n  ${pc.green(pc.bold('Fix'))} (${kb.key}): ${kb.summary}`);
      for (const [i, s] of kb.steps.entries()) console.log(`    ${i + 1}. ${s}`);
    } else {
      if (d.error?.startsWith('custom error 0x')) console.log(pc.dim("\n  Unknown selector: pass your contract's ABI with --abi out/X.sol/X.json"));
      console.log(pc.dim(`\n  No curated fix. Ask the community (bounty optional): ${ask}`));
    }
    console.log();
  }
  if (opts.exitCode && !d.success) process.exit(2);
}

export interface EvmSimOptions {
  deploy?: string;
  call?: string;
  data?: string;
  value?: string;
  from?: string;
  rpc?: string;
  abi?: string;
  json?: boolean;
  exitCode?: boolean;
}

export async function simulateEvm(opts: EvmSimOptions): Promise<void> {
  if (opts.deploy && opts.call) fail(opts.json, 'Use --deploy or --call, not both.');
  if (!opts.from || !ADDRESS.test(opts.from)) fail(opts.json, "--from needs the sender's EVM address (0x + 40 hex): its balance decides the 1010 check.");
  if (opts.call && !ADDRESS.test(opts.call)) fail(opts.json, '--call needs a contract address (0x + 40 hex).');
  const extra = (opts.data ?? '').replace(/^0x/, '');
  if (!/^([0-9a-fA-F]{2})*$/.test(extra)) fail(opts.json, '--data must be hex.');
  let wei = 0n;
  let payload = `0x${extra}`;
  let known: Record<string, string> = {};
  try {
    wei = potToWei(opts.value ?? '0');
    if (opts.deploy) payload = loadBytecode(opts.deploy) + extra;
    const abiPath = opts.abi ?? opts.deploy;
    if (abiPath) known = selectorsFromAbi(abiPath);
  } catch (e) {
    fail(opts.json, (e as Error).message);
  }
  const url = opts.rpc ?? V3_EVM_RPC;
  let p: Awaited<ReturnType<typeof preflight>>;
  try {
    p = await preflight(url, opts.from, payload, {to: opts.call, value: wei, known});
  } catch (e) {
    fail(opts.json, `Could not reach the eth-rpc at ${url}: ${(e as Error).message}`);
  }
  const cost = p.gas === null ? null : p.gas * p.price;
  const fails = p.verdict === 'insufficient' || p.verdict === 'revert' || p.verdict === 'error';
  const pot = (v: bigint | null) => (v === null ? null : Number(v) / 1e18);
  if (opts.json) {
    console.log(JSON.stringify({
      mode: opts.deploy ? 'deploy' : 'call', from: p.sender, to: p.to, verdict: p.verdict, willFail: fails,
      gas: p.gas === null ? null : Number(p.gas), gasPrice: Number(p.price), costPot: pot(cost),
      balancePot: pot(p.balance), valuePot: pot(p.value), error: p.error ?? null, reason: p.reason ?? null,
      rawRevert: p.rawRevert ?? null, rpcError: p.rpcError ?? null,
      kbKey: p.verdict === 'insufficient' ? 'txpool.InvalidTransaction' : null,
    }));
  } else {
    const verdicts = {
      ok: pc.green('likely SUCCEED'),
      tight: pc.yellow('likely SUCCEED, but under 30% headroom — a gas-price tick can flip it to 1010'),
      insufficient: pc.red('would FAIL — the pool rejects it as 1010 Invalid Transaction (balance < gas × price + value)'),
      revert: pc.red(`would REVERT — ${p.error ?? 'no revert data'}`),
      error: pc.red(`rejected by the node — ${p.rpcError ?? ''}`),
    };
    const rows: [string, string][] = [['From', p.sender], ['To', p.to ?? '(new contract)']];
    if (p.value) rows.push(['Value', `${formatPot(p.value)} POT`]);
    rows.push(['Sender balance', `${formatPot(p.balance)} POT`]);
    if (cost !== null) {
      rows.push(['Estimated gas', `${p.gas?.toLocaleString('en-US')} × ${p.price} wei`]);
      rows.push(['Estimated cost', `${formatPot(cost)} POT`]);
    }
    rows.push(['Prediction', verdicts[p.verdict]]);
    console.log(`\n  ${pc.bold(`pdk-ts simulate --${opts.deploy ? 'deploy' : 'call'}`)}${pc.dim('  (V3 EVM preview — not submitted)')}\n`);
    const w = Math.max(...rows.map(([k]) => k.length));
    for (const [k, v] of rows) console.log(`  ${pc.dim(k.padEnd(w))}  ${v}`);
    if (p.reason && p.reason !== p.error) console.log(pc.dim(`\n  reason: ${p.reason}`));
    if (p.verdict === 'insufficient') console.log('\n  See pdk-ts explain --name txpool.InvalidTransaction');
    if (opts.deploy && cost !== null) {
      console.log(pc.dim('\n  Code is stored once per hash: redeploying identical bytecode skips the code deposit.'));
    }
    console.log(pc.dim('  Nothing was submitted (eth_estimateGas dry-run + balance check).\n'));
  }
  if (opts.exitCode && fails) process.exit(2);
}

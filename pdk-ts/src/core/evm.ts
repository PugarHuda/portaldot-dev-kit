/**
 * FailLens for Solidity on Portaldot V3 (pallet-revive's eth-rpc). Port of `pdk/core/evm.py`:
 * - `diagnose`: callTracer → deepest failing frame → revert data → a name;
 * - `preflight`: eth_estimateGas executes the code (a revert comes back with its data) but never
 *   checks the balance, which the pool does later as an opaque `1010 Invalid Transaction`.
 * Node 18+ `fetch`; keccak from @polkadot/util-crypto (already a dependency).
 */

import {readFileSync} from 'node:fs';
import {keccakAsU8a} from '@polkadot/util-crypto';

export const V3_EVM_RPC = 'https://test-evm-rpc-v3.portaldot.dev';
export const EVM_DECIMALS = 18; // msg.value units; native POT has 14
// ponytail: one fixed margin, same as Python. Gas price drifts and wallets pad the limit.
export const HEADROOM = 1.3;

export const PANIC_CODES: Record<number, string> = {
  1: 'assert(false)',
  17: 'arithmetic overflow/underflow',
  18: 'division or modulo by zero',
  33: 'invalid enum value',
  34: 'bad storage byte array encoding',
  49: 'pop() on an empty array',
  50: 'array index out of bounds',
  65: 'out of memory / too large allocation',
  81: 'call to an uninitialised function pointer',
};

export class RpcError extends Error {
  constructor(
    method: string,
    readonly code: number | undefined,
    readonly data: string | undefined,
    message: string,
  ) {
    super(`${method}: ${message}`);
  }
}

export async function rpc<T = unknown>(url: string, method: string, params: unknown[]): Promise<T> {
  const res = await fetch(url, {
    method: 'POST',
    // The V3 eth-rpc answers 403 without a User-Agent.
    headers: {'content-type': 'application/json', 'user-agent': 'pdk-ts'},
    body: JSON.stringify({jsonrpc: '2.0', id: 1, method, params}),
  });
  const body = (await res.json()) as {result?: T; error?: {code?: number; message?: string; data?: string}};
  if (body.error) throw new RpcError(method, body.error.code, body.error.data, body.error.message ?? 'error');
  return body.result as T;
}

const hex = (u: Uint8Array): string => Buffer.from(u).toString('hex');

export function selector(signature: string): string {
  return `0x${hex(keccakAsU8a(signature).slice(0, 4))}`;
}

interface AbiItem {
  type?: string;
  name?: string;
  inputs?: {type: string; components?: AbiItem['inputs']}[];
}

function abiType(i: {type: string; components?: AbiItem['inputs']}): string {
  if (i.type.startsWith('tuple')) return `(${(i.components ?? []).map(abiType).join(',')})${i.type.slice(5)}`;
  return i.type;
}

/** Selector → signature for every function and error in a plain ABI or a Foundry/Hardhat artifact. */
export function selectorsFromAbi(path: string): Record<string, string> {
  const data = JSON.parse(readFileSync(path, 'utf8')) as AbiItem[] | {abi: AbiItem[]};
  const abi = Array.isArray(data) ? data : data.abi;
  const out: Record<string, string> = {};
  for (const item of abi ?? []) {
    if (item.type === 'function' || item.type === 'error') {
      const sig = `${item.name}(${(item.inputs ?? []).map(abiType).join(',')})`;
      out[selector(sig)] = sig;
    }
  }
  return out;
}

/** Creation bytecode from a Foundry/Hardhat artifact or a raw hex file. */
export function loadBytecode(path: string): string {
  const text = readFileSync(path, 'utf8').trim();
  let bc: unknown = text;
  if (text.startsWith('{')) {
    const j = JSON.parse(text) as {bytecode?: string | {object?: string}};
    bc = typeof j.bytecode === 'object' ? j.bytecode?.object : j.bytecode;
  }
  if (typeof bc !== 'string' || !/^(0x)?[0-9a-fA-F]{2,}$/.test(bc)) {
    throw new Error(`${path}: no creation bytecode found (expected an artifact with 'bytecode' or a hex file)`);
  }
  return bc.startsWith('0x') ? bc : `0x${bc}`;
}

export async function lookupSelectors(selectors: string[]): Promise<Record<string, string>> {
  if (!selectors.length) return {};
  try {
    const url = `https://api.openchain.xyz/signature-database/v1/lookup?function=${selectors.join(',')}&filter=true`;
    const j = (await (await fetch(url, {headers: {'user-agent': 'pdk-ts'}})).json()) as {
      result?: {function?: Record<string, {name: string}[] | null>};
    };
    const out: Record<string, string> = {};
    for (const [sel, hits] of Object.entries(j.result?.function ?? {})) if (hits?.[0]) out[sel] = hits[0].name;
    return out;
  } catch {
    return {}; // offline / DB down: callers fall back to the raw selector
  }
}

function word(data: string, i: number): bigint {
  return BigInt(`0x${data.slice(i * 64, i * 64 + 64) || '0'}`);
}

/** [error, reason, selector] for raw revert data. */
export function decodeRevert(dataHex: string | null | undefined): [string | null, string | null, string | null] {
  if (!dataHex || dataHex === '0x' || dataHex.length < 10) return [null, null, null];
  const sel = dataHex.slice(0, 10).toLowerCase();
  const body = dataHex.slice(10);
  if (sel === '0x08c379a0') {
    const off = Number(word(body, 0)) * 2;
    const len = Number(BigInt(`0x${body.slice(off, off + 64)}`));
    const msg = Buffer.from(body.slice(off + 64, off + 64 + len * 2), 'hex').toString('utf8');
    return [`Error("${msg}")`, msg, sel];
  }
  if (sel === '0x4e487b71') {
    const code = Number(word(body, 0));
    return [`Panic(0x${code.toString(16).padStart(2, '0')})`, PANIC_CODES[code] ?? 'unknown panic code', sel];
  }
  return [null, null, sel];
}

interface Frame {
  type?: string;
  to?: string;
  error?: string;
  output?: string;
  calls?: Frame[];
}

/** Walk to the deepest frame that carries an error: the root cause. */
export function failingPath(frame: Frame, path: Frame[] = []): Frame[] {
  path.push(frame);
  const child = (frame.calls ?? []).find((c) => c.error);
  return child ? failingPath(child, path) : path;
}

export interface EvmDiagnosis {
  tx: string;
  success: boolean;
  to?: string | null;
  function?: string | null;
  error?: string | null;
  reason?: string | null;
  rawRevert?: string | null;
  traceError?: string | null;
  kbHint?: string | null;
  path: string[];
}

export async function diagnose(
  url: string,
  txHash: string,
  opts: {known?: Record<string, string>; offline?: boolean} = {},
): Promise<EvmDiagnosis | null> {
  const receipt = await rpc<{status?: string; to?: string} | null>(url, 'eth_getTransactionReceipt', [txHash]);
  if (!receipt) return null;
  const known = opts.known ?? {};
  const d: EvmDiagnosis = {tx: txHash, success: receipt.status === '0x1', to: receipt.to ?? null, path: []};
  const tx = (await rpc<{input?: string} | null>(url, 'eth_getTransactionByHash', [txHash])) ?? {};
  const fnSel = (tx.input ?? '0x').slice(0, 10);
  if (d.success) {
    d.function = known[fnSel] ?? (opts.offline ? null : (await lookupSelectors([fnSel]))[fnSel] ?? null);
    return d;
  }
  const trace = await rpc<Frame>(url, 'debug_traceTransaction', [txHash, {tracer: 'callTracer'}]);
  const frames = failingPath(trace);
  const leaf = frames[frames.length - 1];
  d.traceError = leaf.error ?? null;
  d.rawRevert = leaf.output ?? null;
  const [err, reason, sel] = decodeRevert(d.rawRevert);
  d.error = err;
  d.reason = reason;
  d.path = frames.map((f) => `${f.type ?? 'CALL'} ${f.to ?? '(create)'}`);
  const missing = [fnSel, sel ?? ''].filter((s) => s && !(s in known));
  const names = {...(opts.offline ? {} : await lookupSelectors(missing)), ...known};
  d.function = names[fnSel] ?? null;
  if (d.error === null && sel) d.error = names[sel] ?? `custom error ${sel}`;
  // A non-revert failure (out of gas, a revive dispatch error) shows up as text.
  if (d.traceError && d.traceError !== 'execution reverted') {
    d.kbHint = (d.traceError.match(/\b[A-Z][A-Za-z]+\b/g) ?? []).find((w) => w.length > 6) ?? null;
  }
  return d; // custom errors are the contract's own vocabulary: never mapped onto pallet KB entries
}

export type Verdict = 'ok' | 'tight' | 'insufficient' | 'revert' | 'error';

/** 'ok', 'tight' (under HEADROOM) or 'insufficient' (the pool answers 1010). */
export function fundingVerdict(gas: bigint, price: bigint, balance: bigint, value = 0n): Verdict {
  const cost = gas * price;
  if (balance < cost + value) return 'insufficient';
  if (balance < (cost * 13n) / 10n + value) return 'tight';
  return 'ok';
}

export interface Preflight {
  sender: string;
  to: string | null;
  value: bigint;
  price: bigint;
  balance: bigint;
  gas: bigint | null;
  verdict: Verdict;
  error?: string | null;
  reason?: string | null;
  rawRevert?: string | null;
  rpcError?: string | null;
}

export async function preflight(
  url: string,
  sender: string,
  data: string,
  opts: {to?: string; value?: bigint; known?: Record<string, string>; offline?: boolean} = {},
): Promise<Preflight> {
  const value = opts.value ?? 0n;
  const tx: Record<string, string> = {from: sender, data};
  if (opts.to) tx.to = opts.to;
  if (value) tx.value = `0x${value.toString(16)}`;
  const p: Preflight = {
    sender,
    to: opts.to ?? null,
    value,
    price: BigInt(await rpc<string>(url, 'eth_gasPrice', [])),
    balance: BigInt(await rpc<string>(url, 'eth_getBalance', [sender, 'latest'])),
    gas: null,
    verdict: 'ok',
  };
  try {
    p.gas = BigInt(await rpc<string>(url, 'eth_estimateGas', [tx]));
  } catch (e) {
    if (!(e instanceof RpcError)) throw e;
    if (e.code !== 3) {
      // value > balance lands here (gas is never checked): the same 1010 at the pool.
      p.verdict = e.message.includes('insufficient funds') ? 'insufficient' : 'error';
      p.rpcError = e.message;
      return p;
    }
    p.verdict = 'revert';
    p.rawRevert = e.data ?? null;
    const [err, reason, sel] = decodeRevert(e.data);
    p.error = err;
    p.reason = reason;
    if (err === null && sel) {
      const names = {...(opts.offline || opts.known?.[sel] ? {} : await lookupSelectors([sel])), ...opts.known};
      p.error = names[sel] ?? `custom error ${sel}`;
    }
    return p;
  }
  p.verdict = fundingVerdict(p.gas, p.price, p.balance, value);
  return p;
}

/** "1.5" POT → wei (18 decimals), exact: no float. */
export function potToWei(pot: string): bigint {
  const m = /^(\d+)(?:\.(\d{0,18}))?$/.exec(pot.trim());
  if (!m) throw new Error(`--value must be a non-negative number of POT, got ${JSON.stringify(pot)}`);
  return BigInt(m[1]) * 10n ** 18n + BigInt((m[2] ?? '').padEnd(18, '0') || '0');
}

export function formatPot(wei: bigint, digits = 6): string {
  const s = wei.toString().padStart(19, '0');
  return `${s.slice(0, -18).replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${s.slice(-18, -18 + digits)}`;
}

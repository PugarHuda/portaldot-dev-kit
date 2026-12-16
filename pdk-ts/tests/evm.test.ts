/** Solidity on V3: revert decoding + the preflight that predicts the pool's opaque 1010. Mirrors tests/test_evm.py. */
import {mkdtempSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {afterEach, describe, expect, it, vi} from 'vitest';
import {
  decodeRevert,
  failingPath,
  formatPot,
  fundingVerdict,
  loadBytecode,
  potToWei,
  preflight,
  RpcError,
  selectorsFromAbi,
} from '../src/core/evm.js';

const w = (n: number | bigint) => BigInt(n).toString(16).padStart(64, '0');

function mockRpc(replies: Record<string, unknown>) {
  vi.stubGlobal('fetch', async (_url: string, init: {body: string}) => {
    const {method} = JSON.parse(init.body) as {method: string};
    const r = replies[method];
    const body = r instanceof RpcError ? {error: {code: r.code, data: r.data, message: r.message}} : {result: r};
    return {json: async () => body};
  });
}

afterEach(() => vi.unstubAllGlobals());

describe('decodeRevert', () => {
  it('reads Error(string), Panic and leaves custom selectors to the caller', () => {
    const msg = Buffer.from('not owner').toString('hex');
    const err = `0x08c379a0${w(32)}${w(9)}${msg.padEnd(64, '0')}`;
    expect(decodeRevert(err).slice(0, 2)).toEqual(['Error("not owner")', 'not owner']);
    expect(decodeRevert(`0x4e487b71${w(0x11)}`).slice(0, 2)).toEqual(['Panic(0x11)', 'arithmetic overflow/underflow']);
    expect(decodeRevert('0x1cdde67b')).toEqual([null, null, '0x1cdde67b']);
    expect(decodeRevert('0x')).toEqual([null, null, null]);
  });

  it('follows the erroring child to the root cause', () => {
    const leaf = {to: '0xb', error: 'execution reverted', output: '0x1cdde67b'};
    expect(failingPath({to: '0xa', error: 'execution reverted', calls: [{to: '0xc'}, leaf]}).at(-1)).toBe(leaf);
  });
});

describe('artifacts', () => {
  it('reads bytecode and selectors from a Foundry artifact', () => {
    const dir = mkdtempSync(join(tmpdir(), 'pdk-evm-'));
    const a = join(dir, 'A.json');
    writeFileSync(a, JSON.stringify({bytecode: {object: '0x6000'}, abi: [{type: 'error', name: 'Closed', inputs: []}]}));
    expect(loadBytecode(a)).toBe('0x6000');
    expect(selectorsFromAbi(a)).toEqual({'0x1cdde67b': 'Closed()'});
  });
});

describe('preflight', () => {
  it('has the same funding thresholds as Python', () => {
    expect(fundingVerdict(100n, 10n, 999n)).toBe('insufficient');
    expect(fundingVerdict(100n, 10n, 1000n)).toBe('tight');
    expect(fundingVerdict(100n, 10n, 1300n)).toBe('ok');
  });

  it('catches the 1010 the pool would hide', async () => {
    mockRpc({eth_gasPrice: '0xa', eth_getBalance: '0x1f4', eth_estimateGas: '0x64'});
    const p = await preflight('u', `0x${'11'.repeat(20)}`, '0x6000');
    expect(p.verdict).toBe('insufficient');
  });

  it('names a revert from the known ABI without a network lookup', async () => {
    mockRpc({eth_gasPrice: '0x1', eth_getBalance: '0x0',
      eth_estimateGas: new RpcError('eth_estimateGas', 3, '0x1cdde67b', 'execution reverted')});
    const p = await preflight('u', `0x${'11'.repeat(20)}`, '0x', {to: `0x${'22'.repeat(20)}`, known: {'0x1cdde67b': 'Closed()'}});
    expect([p.verdict, p.error]).toEqual(['revert', 'Closed()']);
  });

  it('converts POT exactly', () => {
    expect(potToWei('1.5')).toBe(1_500_000_000_000_000_000n);
    expect(formatPot(143_473_690_963_388_580_000n)).toBe('143.473690');
    expect(() => potToWei('-1')).toThrow();
  });
});

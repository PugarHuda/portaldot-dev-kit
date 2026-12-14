/**
 * KB ↔ Index consistency guard.
 *
 * Silent drift between the offline `error_index.json` and the curated
 * `error_fixes.yaml` is the class of bug that would erode trust the
 * fastest — user gets a WRONG error name back. These tests are the
 * canary.
 */

import {describe, it, expect} from 'vitest';
import {readFileSync} from 'node:fs';
import {loadKb, loadIndex, kbSize, indexSize, INDEX_SPEC_NAME, INDEX_SPEC_VERSION, indexMatchesChain, indexDrift, indexMeta} from '../src/core/kb.js';

describe('KB / index consistency', () => {
  it('index and KB both load with non-trivial content', () => {
    expect(indexSize()).toBeGreaterThan(100);
    expect(kbSize()).toBeGreaterThan(10);
  });

  it('every KB key resolves to a valid pallet.Error shape', () => {
    for (const entry of loadKb().values()) {
      expect(entry.key).toMatch(/^[a-z][a-z0-9_]+\.[A-Z][A-Za-z0-9]*$/);
      expect(entry.summary.length).toBeGreaterThan(0);
      expect(entry.steps.length).toBeGreaterThan(0);
    }
  });

  it('all KB entries reference names present in the offline index (case-insensitive)', () => {
    const kb = loadKb();
    const index = loadIndex();
    // portaldot-v3 entries are checked against the V3 runtime's own error names.
    const v3 = JSON.parse(readFileSync(new URL('../../pdk/data/error_index.portaldot-v3.json', import.meta.url), 'utf8'));
    const indexNames = new Set([...Object.values(index), ...Object.values(v3.index as Record<string, string>)].map((n) => n.toLowerCase()));
    const orphans: string[] = [];
    for (const entry of kb.values()) {
      // `dispatch.*` entries are top-level DispatchError variants, not
      // module errors — they legitimately live outside the index.
      if (entry.key.startsWith('dispatch.') || entry.key.startsWith('txpool.')) continue; // txpool.*: pool rejections, no module index
      if (!indexNames.has(entry.key.toLowerCase())) orphans.push(entry.key);
    }
    // If this ever fails, run extract_index.py against a fresh Portaldot
    // node and refresh error_index.json (or promote the entry to a
    // `dispatch.*` key if it's a top-level variant).
    expect(orphans, `KB entries with no matching index name: ${orphans.join(', ')}`).toEqual([]);
  });

  it('index fingerprint constants match the shipped file assumption', () => {
    expect(INDEX_SPEC_NAME).toBe('portaldot');
    expect(INDEX_SPEC_VERSION).toBeGreaterThanOrEqual(1002);
  });

  it('indexMatchesChain flags drift against a different spec', () => {
    // Positive: the compiled constants agree with themselves.
    expect(indexMatchesChain(INDEX_SPEC_NAME, INDEX_SPEC_VERSION)).toBe(true);
    // Negative: a different chain name → mismatch.
    expect(indexMatchesChain('polkadot', INDEX_SPEC_VERSION)).toBe(false);
    // Negative: same chain, different version → mismatch.
    expect(indexMatchesChain(INDEX_SPEC_NAME, INDEX_SPEC_VERSION + 1)).toBe(false);
  });

  it('indexDrift reports no drift for the shipped sidecar', () => {
    // The bundled meta.json is authored to match INDEX_SPEC_* constants;
    // if this ever fails, someone shipped a drift regression.
    const d = indexDrift();
    expect(d.drift, `drift detected: ${d.reason}`).toBe(false);
    expect(d.reason).toBeUndefined();
  });

  it('indexMeta returns a well-formed sidecar', () => {
    const meta = indexMeta();
    // Sidecar may be absent on a stripped-down install; when present
    // the shape must be valid.
    if (!meta) return;
    expect(meta.specName?.toLowerCase()).toBe(INDEX_SPEC_NAME);
    expect(typeof meta.specVersion).toBe('number');
  });
});

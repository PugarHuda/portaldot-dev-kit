"use client";
import { useCallback, useEffect, useState } from "react";
import { createPublicClient, createWalletClient, custom, defineChain, formatEther, http, parseEther, toHex } from "viem";
import abi from "../lib/hubAbi.json";

// ponytail: testnet only until Portaldot publishes the Mainnet V3 EVM RPC; then add a second chain here.
const CHAIN = defineChain({
  id: 420420777,
  name: "Portaldot V3 Testnet",
  nativeCurrency: { name: "tPOT", symbol: "tPOT", decimals: 18 },
  rpcUrls: { default: { http: ["https://test-evm-rpc-v3.portaldot.dev"] } },
});
// V3 testnet deployment (2026-12-14); override per environment.
const ADDRESS = process.env.NEXT_PUBLIC_HUB_ADDRESS || "0xfDdf91c7a52Eb4dc47cB1D142b4b2a81ab8ae22e";
const pub = createPublicClient({ chain: CHAIN, transport: http() });

async function loadAll() {
  const read = (functionName, args = []) => pub.readContract({ address: ADDRESS, abi, functionName, args });
  const [nb, nf] = await Promise.all([read("bountyCount"), read("fixCount")]);
  const bounties = await Promise.all(
    [...Array(Number(nb)).keys()].map(async (i) => {
      const [poster, amount, , closed, txHash, note] = await read("bounties", [BigInt(i)]);
      const na = Number(await read("answerCount", [BigInt(i)]));
      const answers = await Promise.all([...Array(na).keys()].map((j) => read("answers", [BigInt(i), BigInt(j)])));
      return { id: i, poster, amount, closed, txHash, note, answers };
    }),
  );
  const fixes = await Promise.all(
    [...Array(Number(nf)).keys()].map(async (i) => {
      const [author, upvotes, tipped, errorKey, body] = await read("fixes", [BigInt(i)]);
      return { id: i, author, upvotes, tipped, errorKey, body };
    }),
  );
  return { bounties: bounties.reverse(), fixes: fixes.sort((a, b) => b.upvotes - a.upvotes) };
}

const short = (a) => `${a.slice(0, 6)}…${a.slice(-4)}`;

export default function Hub() {
  const [account, setAccount] = useState(null);
  const [data, setData] = useState({ bounties: [], fixes: [] });
  const [msg, setMsg] = useState("");
  const [f, setF] = useState({ tx: "", note: "", amount: "1", key: "", body: "" });

  const refresh = useCallback(() => ADDRESS && loadAll().then(setData).catch((e) => setMsg(e.shortMessage || e.message)), []);
  useEffect(() => { refresh(); }, [refresh]);

  async function connect() {
    if (!window.ethereum) return setMsg("No EVM wallet found. Install MetaMask or the Portaldot Wallet extension.");
    const [a] = await window.ethereum.request({ method: "eth_requestAccounts" });
    try {
      await window.ethereum.request({ method: "wallet_switchEthereumChain", params: [{ chainId: toHex(CHAIN.id) }] });
    } catch {
      await window.ethereum.request({
        method: "wallet_addEthereumChain",
        params: [{ chainId: toHex(CHAIN.id), chainName: CHAIN.name, nativeCurrency: CHAIN.nativeCurrency, rpcUrls: CHAIN.rpcUrls.default.http }],
      });
    }
    setAccount(a);
  }

  async function send(functionName, args, value) {
    if (!account) return setMsg("Connect a wallet first.");
    try {
      setMsg(`Sending ${functionName}…`);
      const wallet = createWalletClient({ account, chain: CHAIN, transport: custom(window.ethereum) });
      const hash = await wallet.writeContract({ address: ADDRESS, abi, functionName, args, value });
      await pub.waitForTransactionReceipt({ hash });
      setMsg(`✓ ${functionName} confirmed: ${hash}`);
      refresh();
    } catch (e) {
      // A revert's name (NotPoster, AlreadyUpvoted…) is the useful part; viem puts it in shortMessage.
      setMsg(`✗ ${e.shortMessage || e.message}. Decode it: pdk explain <Pallet.Error>`);
    }
  }

  const set = (k) => (e) => setF({ ...f, [k]: e.target.value });
  const txHash = /^0x[0-9a-fA-F]{64}$/.test(f.tx) ? f.tx : null;

  if (!ADDRESS) return <div className="note">FailLens Hub contract is not deployed yet.</div>;

  return (
    <>
      <div className="btns" style={{ marginBottom: 16 }}>
        {account ? <span className="mono">{short(account)}</span> : <button className="btn primary" onClick={connect}>Connect wallet</button>}
        <span className="mono" style={{ color: "var(--muted)" }}>{msg}</span>
      </div>

      <section className="grid">
        <div className="d-card col-6">
          <h2>Help Board: post a stuck tx</h2>
          <input className="fl-input" placeholder="Failed tx hash (0x…64 hex)" value={f.tx} onChange={set("tx")} />
          <input className="fl-input" placeholder="What you tried / the error pdk showed" value={f.note} onChange={set("note")} />
          <input className="fl-input" type="number" min="0" step="0.1" placeholder="Bounty (POT)" value={f.amount} onChange={set("amount")} />
          <button className="btn primary" disabled={!txHash || !(Number(f.amount) > 0)}
            onClick={() => send("postBounty", [txHash, f.note], parseEther(f.amount))}>Post bounty</button>
        </div>

        <div className="d-card col-6">
          <h2>Fix KB: share a fix</h2>
          <input className="fl-input" placeholder="Error key, e.g. revive.AccountUnmapped" value={f.key} onChange={set("key")} />
          <input className="fl-input" placeholder="The fix (text or a link)" value={f.body} onChange={set("body")} />
          <button className="btn primary" disabled={!f.key || !f.body} onClick={() => send("submitFix", [f.key, f.body])}>Submit fix</button>
        </div>

        <div className="d-card col-6">
          <h2>Open bounties</h2>
          {data.bounties.length === 0 && <p>None yet.</p>}
          {data.bounties.map((b) => (
            <div key={b.id} style={{ borderTop: "1px solid var(--border)", padding: "10px 0" }}>
              <div className="mono">#{b.id} · {formatEther(b.amount)} POT · {b.closed ? "closed" : "open"} · {short(b.poster)}</div>
              <div className="mono" style={{ fontSize: 12 }}>{b.txHash}</div>
              <p>{b.note}</p>
              {b.answers.map(([helper, body], j) => (
                <div key={j} style={{ paddingLeft: 12 }}>
                  ↳ {short(helper)}: {body}{" "}
                  {!b.closed && account?.toLowerCase() === b.poster.toLowerCase() && (
                    <button className="btn" onClick={() => send("award", [BigInt(b.id), BigInt(j)])}>Award</button>
                  )}
                </div>
              ))}
              {!b.closed && (
                <button className="btn" onClick={() => { const t = prompt("Your answer"); t && send("answer", [BigInt(b.id), t]); }}>Answer</button>
              )}
            </div>
          ))}
        </div>

        <div className="d-card col-6">
          <h2>Community fixes</h2>
          {data.fixes.length === 0 && <p>None yet.</p>}
          {data.fixes.map((x) => (
            <div key={x.id} style={{ borderTop: "1px solid var(--border)", padding: "10px 0" }}>
              <div className="mono">{x.errorKey} · ▲{x.upvotes} · {formatEther(x.tipped)} POT tipped · {short(x.author)}</div>
              <p>{x.body}</p>
              <div className="btns">
                <button className="btn" onClick={() => send("upvote", [BigInt(x.id)])}>▲ Upvote</button>
                <button className="btn" onClick={() => send("tip", [BigInt(x.id)], parseEther("1"))}>Tip 1 POT</button>
              </div>
            </div>
          ))}
        </div>
      </section>
    </>
  );
}

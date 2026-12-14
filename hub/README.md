# FailLens Hub

An application-layer dApp on top of pdk: a Help Board (post a stuck Portaldot tx with a
POT bounty, helpers answer, the poster awards one, refund after 14 days) and a community
Fix KB (submit a fix for an error key, upvote once per address, tip the author directly).

Contract: `src/FailLensHub.sol`. UI: `site/app/hub` (set `NEXT_PUBLIC_HUB_ADDRESS`).

```bash
forge test                                   # 7 tests
forge create src/FailLensHub.sol:FailLensHub --broadcast \
  --rpc-url https://test-evm-rpc-v3.portaldot.dev --private-key $KEY
```

Portaldot V3 (pallet-revive) accepts plain EVM bytecode via its eth-rpc, so stock
solc/Foundry works; no resolc needed. Before deploying, map the deployer once:
`pdk call Revive map_account --from <key URI> --node testnet`.

## Cross-chain: fund a bounty from BSC via iBridge

Most POT liquidity sits on BSC as WPOT (`0x123b…a999`). To post a bounty with it:

1. Bridge WPOT → POT at [bridge.portaldot.dev](https://bridge.portaldot.dev). Under the hood
   the bridge takes a transfer to its regulatory address, then an `/api/bridge/apply`
   order. Fee is 5 POT on BSC → Portaldot and 1 POT on the way back, with a 500 WPOT
   cap per transfer (live values: `bridge-api.portaldot.dev/api/config`).
2. The POT lands on your Portaldot account. Its EVM side is the account's mapped H160
   (`revive.map_account` once), which the Hub uses.
3. Post the bounty on `/hub`. A helper who wins can bridge the payout back to BSC the same way.

ponytail: this is a documented flow, not an in-app bridge widget. Embed the bridge
once its apply API is documented for third parties (it is JWT-gated today).

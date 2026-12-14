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

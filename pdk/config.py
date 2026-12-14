"""Static configuration and defaults for pdk."""

# Default WebSocket endpoint of a local Portaldot dev node.
DEFAULT_NODE_URL = "ws://127.0.0.1:9944"

# Substrate does not index tx hash -> block. When `pdk debug` is given a bare
# tx hash, it scans this many recent blocks looking for the matching extrinsic.
# At ~6s per block, 200 blocks covers roughly the last 20 minutes of history.
RECENT_BLOCKS_SCAN = 200

# Name of the Portaldot node binary expected on PATH. The binary ships for
# Linux and macOS (no Windows build); pdk itself runs natively on Windows.
NODE_BINARY = "portaldot_dev"

# The official Portaldot block explorer (launched May 2026).
EXPLORER_URL = "https://portalscan.portaldot.io"

# `--node` accepts these aliases in place of a URL (resolved in chain.connect).
# mainnet = Mainnet V3.0 (live 2026-10-16), the endpoint iBridge itself uses
# (bridge-api.portaldot.dev/api/config `portaldot_ws_url`). legacy = the
# pre-V3 chain that wss://mainnet.portaldot.io and portalscan still serve.
NETWORKS = {
    "local": DEFAULT_NODE_URL,
    "mainnet": "wss://live-v3-node.portaldot.dev",  # portaldot-v3 3001 (Revive/EVM)
    "testnet": "wss://test-node-v3.portaldot.dev",  # portaldot-v3 3003
    "legacy": "wss://mainnet.portaldot.io",         # portaldot 1002
}

# Explorer per chain name (system_chain); unknown chains fall back to EXPLORER_URL.
# Keyed by chain, not spec: mainnet and testnet share spec name portaldot-v3.
EXPLORERS = {
    "PortaldotV3 Live": "https://scanner-live-v3.portaldot.dev",
    "PortaldotV3 Test": "https://node-console.portaldot.dev",
    "Portaldot Mainnet": EXPLORER_URL,
}

# Public EVM JSON-RPC of the V3 TESTNET (pallet-revive). The mainnet EVM RPC
# isn't published yet, so doctor only names this one on the testnet.
V3_EVM_RPC = "https://test-evm-rpc-v3.portaldot.dev"
V3_EVM_CHAIN_ID = 420420777
V3_TESTNET_CHAIN = "PortaldotV3 Test"

# FailLens (github.com/PugarHuda/faillens): community bounties + fixes, V3 testnet.
HUB_ADDRESS = "0xfDdf91c7a52Eb4dc47cB1D142b4b2a81ab8ae22e"

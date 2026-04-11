A Python script selecting and printing concentrated liquidity pools on **Solana** (**Orca**, **Raydium**, **PancakeSwap** CLMM) and on **Hyper-EVM** (**HyperSwap** V2/V3). Selection uses the same filters in `parameters.yaml` for Solana mints; HyperSwap uses an EVM-oriented symbol/address gate (`hyperswap_pools.py`, `evm_risk_include`).

## Data sources (no API keys)

| Provider     | Endpoint / source |
| ------------ | ----------------- |
| Orca         | `https://api.orca.so/v2/solana` |
| Raydium      | `https://api-v3.raydium.io` (CLMM `list-v2`) |
| PancakeSwap  | `https://sol-explorer.pancakeswap.com/api` (`/cached/v1/pools/info/list`) — **20 pools per page max** (server cap; larger `limit` is ignored). With `--disable-tvl-limit`, extra pages are fetched in parallel to save time. |
| HyperSwap    | `https://yields.llama.fi/pools` (DeFi Llama yields for `hyperswap-v2` / `hyperswap-v3`; Llama chain label **Hyperliquid L1** for these Hyper-EVM pools). **Merkl** `https://api.merkl.xyz/v4/opportunities` merges live reward APR (e.g. **xSWAP**) when Llama omits `apyReward`, keyed by token pair + fee tier from `poolMeta`. Llama rows use an internal pool UUID, not an on-chain pool address; **verbose** mode prints underlying **0x** token addresses and the Llama id. |

These are public HTTPS APIs; **no The Graph token or other API key** is required for this project.

## APR semantics

Printed headers use **`7d`** / **`30d`** for every venue (Raydium/PancakeSwap/HyperSwap map internal `week` / `month` to those labels). All **APR** figures are **annualized** from the binding window.

- **Orca**: 7d and 30d `yieldOverTvl`, annualized; the stricter window drives gate and display.
- **Raydium**: `week.apr` and `month.apr` (percent points); minimum of the two drives the gate; shown as 7d/30d.
- **PancakeSwap Solana**: `week.apr` / `month.apr` (total APR, fees + farm rewards), same min logic; farm pools get a trailing `Note: APR is …% fee + …% rewards`.
- **HyperSwap**: Llama `apy` vs `apyMean30d` (percent points), same min logic; totals add Merkl reward APR when used. Optional `Note:` line for fee vs rewards (same mechanism as PancakeSwap).

## Usage

    usage: best_pools.py [-h] ... [-P NAMES]

- **`pool_provider` in `parameters.yaml`**: `all` (default) runs **Orca**, **Raydium**, **PancakeSwap Solana**, and **HyperSwap**. Use a **YAML list** for a subset, e.g. `[orca, raydium]` or `[hyperswap]`.
- **`-P` / `--pool-provider`**: overrides YAML; comma-separated ids (`orca,raydium,hyperswap`) or `all`. Legacy string `both` is **Orca + Raydium** only.
- **`-t` / `--tvl-weighted-sort`**: sort by `log10(TVL) * APR` instead of APR alone.
- **`-r` / `--risk-off`**: stricter token set on Solana; on HyperSwap, `evm_risk_include` (0x addresses) is ignored when this flag is set (see `parameters.yaml`).
- **`-f` / `--filter`**: filter by token symbol (case-insensitive match on either side of the pair).

Override bases in `parameters.yaml` if needed: `pancakeswap_sol_api_base`, `hyperswap_yields_url`, `hyperswap_merkl_protocol_id`.

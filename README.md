A Python script selecting and printing concentrated liquidity pools across **Orca**, **Raydium**, **PancakeSwap** (Solana CLMM), and **KittenSwap** on **HyperEVM** (chain id 999) when using the default provider set or `all`. Selection uses the same filters in `parameters.yaml`: allowed token symbols (Solana mints in `tokens.csv`, EVM addresses in `evm_tokens.csv` for KittenSwap), minimum TVL, and APR band.

## Data sources (no API keys)

| Provider     | Endpoint |
| ------------ | -------- |
| Orca         | `https://api.orca.so/v2/solana` |
| Raydium      | `https://api-v3.raydium.io` (CLMM `list-v2`) |
| PancakeSwap  | `https://sol-explorer.pancakeswap.com/api` (`/cached/v1/pools/info/list`) — **20 pools per page max** (server cap; larger `limit` is ignored). With `--disable-tvl-limit`, extra pages are fetched in parallel to save time. |
| KittenSwap   | Goldsky-hosted Algebra **subgraph** GraphQL (`kittenswap_subgraph_url` in `parameters.yaml`; default matches [app.kittenswap.finance](https://app.kittenswap.finance/) `cl-analytics-prod`). **No API key** for the public Goldsky URL. |

These are public HTTPS APIs; **no The Graph token or other API key** is required for this project (KittenSwap uses Goldsky’s public subgraph endpoint, not The Graph Studio).

## APR semantics

Printed headers use **`7d`** / **`30d`** for every venue (Raydium/PancakeSwap bind on API `week` / `month`, shown as 7d/30d). All **APR** figures are **annualized** from that window.

- **Orca**: 7d and 30d `yieldOverTvl`, annualized; the stricter window drives gate and display.
- **Raydium**: `week.apr` and `month.apr`; minimum of the two drives the gate; shown as 7d/30d.
- **PancakeSwap Solana**: `week.apr` / `month.apr` (total APR, fees + farm rewards), same min logic; farm pools get a trailing `Note: APR is …% fee + …% rewards`.
- **KittenSwap**: APR is **annualized swap fees ÷ TVL** from `poolDayData` over the last **7** and **30** UTC days; the stricter window drives the gate and display (shown as **7d** / **30d**). A note explains that most fees go to **veKITTEN** holders, not LPs—this is **not** LP fee yield.

## Usage

    usage: best_pools.py [-h] ... [-P NAMES]

- **`pool_provider` in `parameters.yaml`**: `all` (default) queries **Orca, Raydium, PancakeSwap Solana, and KittenSwap**. Use a YAML list to limit providers, e.g. `[orca, raydium]` or `[kittenswap]`.
- **`-P` / `--pool-provider`**: overrides YAML; comma-separated ids (`orca,raydium`, `kittenswap`, …) or `all`. Legacy string `both` is accepted as Orca + Raydium only.
- **`-t` / `--tvl-weighted-sort`**: sort by `log10(TVL) * APR` instead of APR alone.
- **`-r` / `--risk-off`**: stricter token set (see `parameters.yaml`).
- **`-f` / `--filter`**: filter by token symbol (case-insensitive match on either side of the pair).

Override the PancakeSwap base URL with `pancakeswap_sol_api_base` in `parameters.yaml` if needed. For KittenSwap, set `kittenswap_subgraph_url` if Goldsky updates the subgraph version path.

**`evm_tokens.csv`**: same shape as `tokens.csv` (`address`, `symbol`); addresses should be **lowercase `0x`**. Only tokens listed here are eligible for KittenSwap pairs (with the usual `include` / `exclude` / `addr_exclude` rules; `0x` entries in `addr_exclude` are matched case-insensitively).

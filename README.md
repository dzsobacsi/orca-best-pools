A Python script selecting and printing concentrated liquidity pools on Solana across **Orca**, **Raydium**, and **PancakeSwap** (Solana CLMM). Selection uses the same filters in `parameters.yaml`: allowed token symbols, minimum TVL, and APR band.

## Data sources (no API keys)

| Provider     | Endpoint |
| ------------ | -------- |
| Orca         | `https://api.orca.so/v2/solana` |
| Raydium      | `https://api-v3.raydium.io` (CLMM `list-v2`) |
| PancakeSwap  | `https://sol-explorer.pancakeswap.com/api` (`/cached/v1/pools/info/list`) — **20 pools per page max** (server cap; larger `limit` is ignored). With `--disable-tvl-limit`, extra pages are fetched in parallel to save time. |

These are public HTTPS APIs; **no The Graph token or other API key** is required for this project.

## APR semantics

- **Orca**: 7d and 30d `yieldOverTvl`, annualized; the stricter of the two windows drives the gate and display.
- **Raydium**: `week.apr` and `month.apr` (already annualized percentages in the API); minimum of the two drives the gate.
- **PancakeSwap Solana**: **`week.apr`** and **`month.apr`** (total APR, fees + farm rewards); same logic as Raydium — **`min(week, month)`** gates and sorts, and volume comes from the binding window. If that window has farm **`rewardApr`**, an extra line is printed: `APR is …% fee + …% rewards`.

## Usage

    usage: best_pools.py [-h] ... [-P NAMES]

- **`pool_provider` in `parameters.yaml`**: `all` (default) queries Orca, Raydium, and PancakeSwap Solana. Use a **YAML list** to choose a subset, e.g. `[orca, raydium]` or `[pancakeswap]`.
- **`-P` / `--pool-provider`**: overrides YAML; comma-separated ids (`orca,raydium`) or `all`. Legacy string `both` is accepted as Orca + Raydium only.
- **`-t` / `--tvl-weighted-sort`**: sort by `log10(TVL) * APR` instead of APR alone.
- **`-r` / `--risk-off`**: stricter token set (see `parameters.yaml`).
- **`-f` / `--filter`**: filter by token symbol (case-insensitive match on either side of the pair).

Override the PancakeSwap base URL with `pancakeswap_sol_api_base` in `parameters.yaml` if needed.

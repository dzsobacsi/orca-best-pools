#!/usr/bin/env python3
# coding: utf-8

"""
Raydium CLMM pools via API v3 list-v2 (see https://docs.raydium.io/raydium/api-reference/pools).

week.apr / month.apr are treated as already annualized percentage figures (e.g. 14.02 → 14.02% APY),
matching the historical raydium_pools comparison to apr_min (percent). We convert to decimal for
pool_print / sorting and still take min(week, month) for gating like Orca.
"""

from collections import Counter
from config import args, params, tokens
import time

from orca_pools import (
    isgood_token,
    my_key,
    pool_filter,
    pool_print,
    _fetch_json_with_retry,
    _float_str,
    _log,
)


def _rayd_apr_decimal(pool, period_key):
    """APR as decimal (0.14 == 14%). None if missing."""
    block = pool.get(period_key) or {}
    raw = block.get("apr")
    if raw is None:
        return None
    return float(raw) / 100.0


def _rayd_volume(pool, period_key):
    block = pool.get(period_key) or {}
    return _float_str(block.get("volume"))


def fetch_all_raydium_clmm():
    base = params["raydium_api_base"].rstrip("/")
    url = f"{base}/pools/info/list-v2"
    base_q = {
        "poolType": "Concentrated",
        "size": 1000,
        "sortField": "liquidity",
        "sortType": "desc",
    }
    # Same USD floor as filtering; list-v2 has no minTvl query — stop once the last row of a page
    # is at/below this (sorted by liquidity desc, so later pages cannot beat our TVL gate).
    min_tvl_usdc = 0 if args.disable_tvl_limit else float(params["tvl_min"] * 1000)

    hint = f", early-stop when last row tvl ≤ {min_tvl_usdc:g} USD" if min_tvl_usdc > 0 else ""
    _log(f"Fetching Raydium CLMM: GET {url} (size={base_q['size']} per page{hint}) …")
    t0 = time.perf_counter()
    out = []
    next_id = None
    page_idx = 0
    while True:
        page_idx += 1
        q = dict(base_q)
        if next_id:
            q["nextPageId"] = next_id
        body = _fetch_json_with_retry(url, q)
        if not body.get("success"):
            raise RuntimeError(f"Raydium API error: {body}")
        data = body.get("data") or {}
        page = data.get("data") or []
        out.extend(page)
        elapsed = time.perf_counter() - t0
        _log(f"  page {page_idx}: +{len(page)} pools (total {len(out)}, {elapsed:.1f}s elapsed)")
        if min_tvl_usdc > 0 and page:
            last_tvl = _float_str(page[-1].get("tvl"))
            if last_tvl is not None and last_tvl <= min_tvl_usdc:
                _log(
                    f"  stopping early: last pool on page has tvl {last_tvl:,.0f} ≤ "
                    f"min {min_tvl_usdc:,.0f} (liquidity sort desc)"
                )
                break
        next_id = data.get("nextPageId")
        if not next_id:
            break
        time.sleep(0.05)

    _log(f"Fetch done: {len(out)} pools in {time.perf_counter() - t0:.1f}s")
    return out


def _pool_reject_reason_rayd(pool):
    min_tvl = 0 if args.disable_tvl_limit else params["tvl_min"] * 1000

    y_w = _rayd_apr_decimal(pool, "week")
    y_m = _rayd_apr_decimal(pool, "month")
    if y_w is None or y_m is None:
        return "missing_stats"

    mint_a = (pool.get("mintA") or {}).get("address")
    mint_b = (pool.get("mintB") or {}).get("address")
    if not mint_a or not mint_b:
        return "missing_mints"

    tvl = _float_str(pool.get("tvl"))
    if tvl is None:
        return "missing_tvl"

    y_min = min(y_w, y_m)
    if y_min <= params["apr_min"] / 100 or y_min >= params["apr_max"] / 100:
        return "apr_out_of_range"

    if tvl <= min_tvl:
        return "tvl_below_min"

    if not (isgood_token(mint_a) and isgood_token(mint_b)):
        return "token_not_allowed"

    return None


def pool_dict_rayd(pool):
    y_w = _rayd_apr_decimal(pool, "week")
    y_m = _rayd_apr_decimal(pool, "month")
    period = "week" if y_w < y_m else "month"
    y = y_w if period == "week" else y_m
    vol = _rayd_volume(pool, period)
    tvl = _float_str(pool.get("tvl"))

    ma = pool.get("mintA") or {}
    mb = pool.get("mintB") or {}
    addr_a, addr_b = ma.get("address"), mb.get("address")
    sym_a = ma.get("symbol") or tokens.get(addr_a, "?")
    sym_b = mb.get("symbol") or tokens.get(addr_b, "?")

    return {
        "platform": "Raydium",
        "pool": f"{sym_a}-{sym_b}",
        "apr": y,
        "fee": float(pool.get("feeRate") or 0),
        "tvl": tvl,
        "volume": vol if vol is not None else 0.0,
        "week_or_month": period,
        "tokenA": addr_a,
        "tokenB": addr_b,
        "symbolA": sym_a,
        "symbolB": sym_b,
        "address": pool.get("id"),
    }


def get_rayd_pools():
    t0 = time.perf_counter()
    raw = fetch_all_raydium_clmm()
    t1 = time.perf_counter()

    reasons = Counter()
    pools = []
    for p in raw:
        r = _pool_reject_reason_rayd(p)
        if r is None:
            pools.append(pool_dict_rayd(p))
        else:
            reasons[r] += 1

    _log(
        f"Filtering: {len(pools)} passed, {len(raw) - len(pools)} rejected "
        f"({time.perf_counter() - t1:.2f}s)"
    )
    if not args.quiet and reasons:
        top = ", ".join(f"{k}={reasons[k]}" for k in sorted(reasons.keys()))
        _log(f"  rejections: {top}")

    if args.filter:
        before = len(pools)
        pools = pool_filter(pools)
        _log(f"Symbol filter {args.filter!r}: {len(pools)} pools (was {before})")

    _log(f"Total processing (fetch+filter): {time.perf_counter() - t0:.1f}s")
    return pools


def main():
    pools = get_rayd_pools()
    pools.sort(key=my_key(), reverse=True)
    for p in pools[: args.display_limit]:
        pool_print(p)


if __name__ == "__main__":
    main()

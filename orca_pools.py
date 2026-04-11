#!/usr/bin/env python3
# coding: utf-8

from collections import Counter
from config import args, params, tokens
from math import log10
import sys
import time
import requests

# Orca schema: feeRate is hundredths of a basis point; LP share matches v1 lpFeeRate scale.
FEE_RATE_SCALE = 1_000_000

# Orca stats.*.yieldOverTvl is return over that window (decimal, e.g. 0.0058 ≈ 0.58% over 7d).
# APR filters in parameters.yaml are annualized; scale period yields by 365 / window_days.
_STATS_DAYS = {"7d": 7, "30d": 30}


def _annualized_yield(period_yield, period_key):
    if period_yield is None:
        return None
    days = _STATS_DAYS.get(period_key)
    if not days:
        return None
    return float(period_yield) * (365.0 / days)


def _log(msg):
    if not args.quiet:
        print(msg, file=sys.stderr, flush=True)


def _float_str(val):
    if val is None:
        return None
    return float(val)


def _lp_fee_fraction(fee_rate):
    if fee_rate is None:
        return 0.0
    return int(fee_rate) / FEE_RATE_SCALE


def _next_page_cursor(meta):
    if not meta:
        return None
    return (meta.get("cursor") or {}).get("next")


def _fetch_json_with_retry(url, req_params, max_retries=6):
    delay = 1.0
    for attempt in range(max_retries):
        r = requests.get(url, params=req_params, timeout=60)
        if r.status_code == 429:
            if attempt == max_retries - 1:
                r.raise_for_status()
            time.sleep(delay)
            delay = min(delay * 2, 32.0)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("unreachable")


def fetch_all_orca_pools_v2():
    base = params["orca_api_base"].rstrip("/")
    url = f"{base}/pools"
    # Orca minTvl is in USDC; parameters.yaml tvl_min is kUSD (e.g. 10 → $10k).
    min_tvl_usdc = 0 if args.disable_tvl_limit else int(params["tvl_min"] * 1000)

    base_q = {
        "stats": "7d,30d",
        "size": 1000,
        "sortBy": "tvl",
        "sortDirection": "desc",
    }
    if min_tvl_usdc > 0:
        base_q["minTvl"] = min_tvl_usdc

    extra = f", minTvl={min_tvl_usdc}" if min_tvl_usdc > 0 else ""
    _log(f"Fetching Orca pools: GET {url} (stats=7d,30d, size={base_q['size']}{extra}) …")
    t0 = time.perf_counter()
    out = []
    next_cursor = None
    page_idx = 0
    while True:
        page_idx += 1
        q = dict(base_q)
        if next_cursor:
            q["next"] = next_cursor
        body = _fetch_json_with_retry(url, q)
        page = body.get("data") or []
        out.extend(page)
        elapsed = time.perf_counter() - t0
        _log(f"  page {page_idx}: +{len(page)} pools (total {len(out)}, {elapsed:.1f}s elapsed)")
        next_cursor = _next_page_cursor(body.get("meta"))
        if not next_cursor:
            break
        time.sleep(0.05)

    _log(f"Fetch done: {len(out)} pools in {time.perf_counter() - t0:.1f}s")
    return out


def _pool_reject_reason(pool):
    """None if pool passes filters; otherwise a short reason key for stats."""
    min_tvl = 0 if args.disable_tvl_limit else params['tvl_min'] * 1000

    y7 = _stats_yield(pool, "7d")
    y30 = _stats_yield(pool, "30d")
    if y7 is None or y30 is None:
        return "missing_stats"

    y7a = _annualized_yield(y7, "7d")
    y30a = _annualized_yield(y30, "30d")
    if y7a is None or y30a is None:
        return "missing_stats"

    mint_a = (pool.get("tokenA") or {}).get("address")
    mint_b = (pool.get("tokenB") or {}).get("address")
    if not mint_a or not mint_b:
        return "missing_mints"

    tvl = _float_str(pool.get("tvlUsdc"))
    if tvl is None:
        return "missing_tvl"

    y_min = min(y7a, y30a)
    if y_min <= params['apr_min'] / 100 or y_min >= params['apr_max'] / 100:
        return "apr_out_of_range"

    if tvl <= min_tvl:
        return "tvl_below_min"

    if not (isgood_token(mint_a) and isgood_token(mint_b)):
        return "token_not_allowed"

    return None


def get_orca_pools():
    t0 = time.perf_counter()
    raw = fetch_all_orca_pools_v2()
    t1 = time.perf_counter()

    reasons = Counter()
    pools = []
    for p in raw:
        r = _pool_reject_reason(p)
        if r is None:
            pools.append(pool_dict_orca(p))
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


def isgood_token(addr):
    if addr not in tokens:
        return False

    sym = tokens[addr].lower()

    if not args.risk_off and addr in params["risk_include"]:
        return True

    for i in params["include"]:
        if i.lower() in sym \
            and sym not in params['exclude'] \
            and addr not in params['addr_exclude']:
                return True
    return False


def _stats_yield(pool, period):
    st = (pool.get("stats") or {}).get(period) or {}
    return _float_str(st.get("yieldOverTvl"))


def _stats_volume(pool, period):
    st = (pool.get("stats") or {}).get(period) or {}
    return _float_str(st.get("volume"))


def isgood_pool_orca(pool):
    return _pool_reject_reason(pool) is None


def pool_dict_orca(pool):
    y7 = _stats_yield(pool, "7d")
    y30 = _stats_yield(pool, "30d")
    y7a = _annualized_yield(y7, "7d")
    y30a = _annualized_yield(y30, "30d")
    period = "7d" if y7a < y30a else "30d"
    y = y7a if period == "7d" else y30a
    vol = _stats_volume(pool, period)

    ta = pool.get("tokenA") or {}
    tb = pool.get("tokenB") or {}
    sym_a = ta.get("symbol") or "?"
    sym_b = tb.get("symbol") or "?"

    return {
        'platform': 'Orca',
        'pool': f"{sym_a}-{sym_b}",
        'apr': y,
        'fee': _lp_fee_fraction(pool.get("feeRate")),
        'tvl': _float_str(pool.get("tvlUsdc")),
        'volume': vol if vol is not None else 0.0,
        'week_or_month': period,
        'tokenA': ta.get("address"),
        'tokenB': tb.get("address"),
        'symbolA': sym_a,
        'symbolB': sym_b,
        'address': pool.get("address"),
    }


def pool_filter(pools):
    return [p for p in pools \
            if args.filter.lower() == p['symbolA'].lower() \
            or args.filter.lower() == p['symbolB'].lower()]


def _format_usd_amount(usd):
    """Human-readable USD / USDC (notional); avoids showing 0 kUSD for small pools."""
    if usd is None:
        return "n/a"
    u = float(usd)
    if u >= 1_000_000:
        return f"{u / 1_000_000:,.2f} MUSD"
    if u >= 1000:
        return f"{u / 1000:,.2f} kUSD"
    return f"{u:,.2f} USD"


def _period_label_for_print(week_or_month):
    """
    Harmonize headers: Orca uses 7d/30d; Raydium/PancakeSwap use week/month in data but
    the same ~7d / ~30d windows, so print 7d / 30d for all.
    """
    if week_or_month == "week":
        return "7d"
    if week_or_month == "month":
        return "30d"
    if week_or_month in ("12h", "24h"):
        return week_or_month
    return week_or_month


def pool_print(p):
    wm = p['week_or_month']
    period_label = _period_label_for_print(wm)
    # Every provider’s APR here is already annualized (the “A” in APR).
    ann_note = " (ann.)"
    print(f"""
    {p['pool']} - {p['platform']} - {period_label} stats → APR{ann_note}
    APR: {p['apr']:>14.0%}
    fee: {p['fee']:>14.2%}
    TVL: {_format_usd_amount(p['tvl']):>18}
    volume: {_format_usd_amount(p['volume']):>14}""")
    if p.get("pcs_apr_breakdown"):
        print(f"    Note: {p['pcs_apr_breakdown']}")

    if args.verbose:
        print(f"    token A:      {p['tokenA']}")
        print(f"    token B:      {p['tokenB']}")
        if p.get("meteora_bin_step") is not None:
            print(f"    DLMM bin_step: {p['meteora_bin_step']}")
        addr = p.get("address") or ""
        if str(addr).startswith("llama:") or str(p.get("platform") or "").startswith(
            "HyperSwap"
        ):
            lid = str(addr).split(":", 1)[-1] if addr else ""
            print(
                f"    pool address: (no on-chain pool id in source) "
                f"EVM tokens above; Llama yields id: {lid or 'n/a'}"
            )
        else:
            print(f"    pool address: {p['address']}")


def my_key():
    def key(p):
        if not args.tvl_weighted_sort:
            return p['apr']
        tvl = p['tvl'] or 0.0
        return p['apr'] * log10(max(tvl, 1e-12))

    return key


def main():
    pools = get_orca_pools()
    pools.sort(key = my_key(), reverse=True)

    for p in pools[:args.display_limit]:
        pool_print(p)


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
# coding: utf-8

"""
PancakeSwap Solana CLMM pools via sol-explorer cached API.

Mirrors Raydium: ``week.apr`` and ``month.apr`` (total = fees + farm rewards per API) are
normalized to decimals, we gate and sort on ``min(week, month)``, and we display volume from the
binding window. If that window has ``rewardApr``, we add an explicit fee vs rewards line.

API numbers mix styles (small totals as fractions, large as percent points); values with
magnitude ``> 1`` are divided by 100 like Raydium's list-v2.

Docs: ``/cached/v1/pools/info/list`` (@pancakeswap/solana-core-sdk POOL_LIST).

Pagination: the explorer **caps responses at 20 pools per page**; larger ``limit`` query params
are ignored (``pagination.limit`` stays 20). There is no larger page size in public responses.
When TVL early-stop is off, remaining pages are fetched **in parallel** (bounded concurrency)
to reduce wall time.
"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import time

from config import args, params, tokens

from orca_pools import (
    isgood_token,
    my_key,
    pool_filter,
    pool_print,
    _fetch_json_with_retry,
    _float_str,
    _log,
)

_MAX_SANE_TVL_USD = 1e11
_LIST_PATH = "/cached/v1/pools/info/list"
# Server-enforced maximum; ?limit= above this is ignored by sol-explorer.
PCS_PAGE_SIZE = 20
_PCS_PARALLEL_MAX_WORKERS = 8


def _pcs_normalize_apr_decimal(raw):
    """
    Map API apr / feeApr / rewardApr scalar to internal decimal (0.12 == 12%% for pool_print).

    Explorer returns small annualized figures as decimals (~0.12 == 12%%) and large ones as
    percent points (~54.7 == 54.7%%), matching empirical list responses.
    """
    if raw is None:
        return None
    x = float(raw)
    if x > 1.0:
        return x / 100.0
    return x


def _pcs_total_apr_decimal(pool, period_key):
    block = pool.get(period_key) or {}
    raw = block.get("apr")
    if raw is None:
        return None
    return _pcs_normalize_apr_decimal(raw)


def _pcs_fee_apr_decimal(pool, period_key):
    block = pool.get(period_key) or {}
    raw = block.get("feeApr")
    if raw is None:
        return None
    return _pcs_normalize_apr_decimal(raw)


def _pcs_reward_apr_decimal_sum(pool, period_key):
    block = pool.get(period_key) or {}
    arr = block.get("rewardApr") or []
    if not isinstance(arr, (list, tuple)):
        return 0.0
    s = 0.0
    for x in arr:
        if x is None:
            continue
        n = _pcs_normalize_apr_decimal(x)
        if n is not None:
            s += n
    return s


def _pcs_volume(pool, period_key):
    block = pool.get(period_key) or {}
    return _float_str(block.get("volume"))


def _tvl_usd(pool):
    raw = _float_str(pool.get("tvl"))
    if raw is None:
        return None
    if raw < 0 or raw > _MAX_SANE_TVL_USD:
        return None
    return raw


def _fetch_pcs_list_page(url, base_q, page_num):
    q = dict(base_q, page=page_num)
    body = _fetch_json_with_retry(url, q)
    if not body.get("success"):
        raise RuntimeError(f"PancakeSwap Solana API error: {body}")
    return body


def fetch_all_pancakeswap_sol_pools():
    base = params["pancakeswap_sol_api_base"].rstrip("/")
    url = f"{base}{_LIST_PATH}"
    base_q = {
        "orderBy": "tvl",
        "protocols": "v3",
        "limit": PCS_PAGE_SIZE,
    }
    min_tvl_usd = 0 if args.disable_tvl_limit else float(params["tvl_min"] * 1000)

    if min_tvl_usd > 0:
        mode = f"sequential pages (early-stop below {min_tvl_usd:g} USD TVL)"
    else:
        mode = f"page 1 then parallel pages (max {_PCS_PARALLEL_MAX_WORKERS} concurrent)"
    _log(
        f"Fetching PancakeSwap Solana CLMM: GET {url} "
        f"(API max {PCS_PAGE_SIZE} pools/page; {mode}) …"
    )
    t0 = time.perf_counter()
    out = []

    body = _fetch_pcs_list_page(url, base_q, 1)
    batch = body.get("data") or []
    out.extend(batch)
    pag = body.get("pagination") or {}
    total_pages = int(pag.get("totalPages") or 1)
    _log(f"  page 1: +{len(batch)} pools (total {len(out)}, {time.perf_counter() - t0:.1f}s)")

    if min_tvl_usd > 0 and batch:
        last_tvl = _tvl_usd(batch[-1])
        if last_tvl is not None and last_tvl <= min_tvl_usd:
            _log(
                f"  stopping early: last pool on page has tvl {last_tvl:,.0f} ≤ "
                f"min {min_tvl_usd:,.0f} (tvl sort desc)"
            )
            _log(f"Fetch done: {len(out)} pools in {time.perf_counter() - t0:.1f}s")
            return out

    if total_pages <= 1 or not batch:
        _log(f"Fetch done: {len(out)} pools in {time.perf_counter() - t0:.1f}s")
        return out

    rest = range(2, total_pages + 1)
    if min_tvl_usd > 0:
        for page in rest:
            body = _fetch_pcs_list_page(url, base_q, page)
            batch = body.get("data") or []
            out.extend(batch)
            _log(f"  page {page}: +{len(batch)} pools (total {len(out)}, {time.perf_counter() - t0:.1f}s)")
            if batch:
                last_tvl = _tvl_usd(batch[-1])
                if last_tvl is not None and last_tvl <= min_tvl_usd:
                    _log(
                        f"  stopping early: last pool on page has tvl {last_tvl:,.0f} ≤ "
                        f"min {min_tvl_usd:,.0f} (tvl sort desc)"
                    )
                    break
            else:
                break
            time.sleep(0.02)
    else:
        workers = min(_PCS_PARALLEL_MAX_WORKERS, total_pages - 1)
        _log(f"  pages 2–{total_pages}: fetching in parallel (up to {workers} concurrent) …")

        def load(pnum):
            return pnum, _fetch_pcs_list_page(url, base_q, pnum)

        by_page = {}
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(load, p) for p in rest]
            for fut in as_completed(futures):
                pnum, b = fut.result()
                by_page[pnum] = b

        for p in rest:
            if p not in by_page:
                continue
            batch = by_page[p].get("data") or []
            out.extend(batch)
        _log(f"  parallel pages done: total {len(out)} pools ({time.perf_counter() - t0:.1f}s)")

    _log(f"Fetch done: {len(out)} pools in {time.perf_counter() - t0:.1f}s")
    return out


def _pool_reject_reason_pcs(pool):
    min_tvl = 0 if args.disable_tvl_limit else params["tvl_min"] * 1000

    y_w = _pcs_total_apr_decimal(pool, "week")
    y_m = _pcs_total_apr_decimal(pool, "month")
    if y_w is None or y_m is None:
        return "missing_stats"

    mint_a = (pool.get("mintA") or {}).get("address")
    mint_b = (pool.get("mintB") or {}).get("address")
    if not mint_a or not mint_b:
        return "missing_mints"

    tvl = _tvl_usd(pool)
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


def _pcs_apr_breakdown_line(pool, period_key):
    rew = _pcs_reward_apr_decimal_sum(pool, period_key)
    if rew <= 1e-14:
        return None
    fee = _pcs_fee_apr_decimal(pool, period_key)
    if fee is None:
        fee = 0.0
    fp = fee * 100.0
    rp = rew * 100.0
    return f"APR is {fp:.1f}% fee + {rp:.1f}% rewards"


def pool_dict_pcs(pool):
    y_w = _pcs_total_apr_decimal(pool, "week")
    y_m = _pcs_total_apr_decimal(pool, "month")
    period = "week" if y_w < y_m else "month"
    y = y_w if period == "week" else y_m
    vol = _pcs_volume(pool, period)
    tvl = _tvl_usd(pool)

    ma = pool.get("mintA") or {}
    mb = pool.get("mintB") or {}
    addr_a, addr_b = ma.get("address"), mb.get("address")
    sym_a = ma.get("symbol") or tokens.get(addr_a, "?")
    sym_b = mb.get("symbol") or tokens.get(addr_b, "?")

    out = {
        "platform": "PancakeSwap",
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
    note = _pcs_apr_breakdown_line(pool, period)
    if note:
        out["pcs_apr_breakdown"] = note
    return out


def get_pancakeswap_pools():
    t0 = time.perf_counter()
    raw = fetch_all_pancakeswap_sol_pools()
    t1 = time.perf_counter()

    reasons = Counter()
    pools = []
    for p in raw:
        r = _pool_reject_reason_pcs(p)
        if r is None:
            pools.append(pool_dict_pcs(p))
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
    pools = get_pancakeswap_pools()
    pools.sort(key=my_key(), reverse=True)
    for p in pools[: args.display_limit]:
        pool_print(p)


if __name__ == "__main__":
    main()

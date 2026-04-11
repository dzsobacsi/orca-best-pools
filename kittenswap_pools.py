#!/usr/bin/env python3
# coding: utf-8

"""
KittenSwap (HyperEVM) CL pools via Goldsky-hosted Algebra analytics subgraph.

Subgraph URL is taken from parameters.yaml (same endpoint as app.kittenswap.finance:
``cl-analytics-prod`` on project ``cmcxkn8h7pwwc01x30a5e6t39``).

APR is **swap-fee yield / TVL** annualized from ``poolDayData`` (feesUSD sums for the last
7 and 30 UTC days). KittenSwap routes most fees to veKITTEN holders, not LPs; see the printed note.
"""

from collections import Counter, defaultdict
import json
import sys
import time

import requests

from config import args, evm_tokens, params

from orca_pools import pool_filter, pool_print, my_key, _float_str, _log

_FEE_SCALE = 1_000_000
_MAX_SANE_TVL_USD = 1e11
_DAY = 86400

_POOLS_QUERY = """
query Pools($first: Int!, $skip: Int!) {
  pools(
    first: $first
    skip: $skip
    orderBy: totalValueLockedUSD
    orderDirection: desc
  ) {
    id
    fee
    totalValueLockedUSD
    token0 { id symbol decimals }
    token1 { id symbol decimals }
  }
}
"""

_DAY_DATA_QUERY = """
query DayData($pools: [String!]!, $dateGte: Int!, $first: Int!, $skip: Int!) {
  poolDayDatas(
    where: { pool_in: $pools, date_gte: $dateGte }
    first: $first
    skip: $skip
    orderBy: date
    orderDirection: desc
  ) {
    pool { id }
    date
    volumeUSD
    feesUSD
    tvlUSD
  }
}
"""

# Hosted subgraphs often cap ``first`` (e.g. Goldsky max 1000).
_MAX_DAY_DATA_FIRST = 1000


def _utc_day_start(ts):
    return int(ts) // _DAY * _DAY


def _post_gql_with_retry(url, payload, max_retries=6):
    delay = 1.0
    for attempt in range(max_retries):
        r = requests.post(url, json=payload, timeout=90)
        if r.status_code == 429:
            if attempt == max_retries - 1:
                r.raise_for_status()
            time.sleep(delay)
            delay = min(delay * 2, 32.0)
            continue
        r.raise_for_status()
        body = r.json()
        errs = body.get("errors")
        if errs:
            raise RuntimeError(f"GraphQL errors: {json.dumps(errs)[:800]}")
        return body
    raise RuntimeError("unreachable")


def _evm_addr_excluded(addr_lower):
    for e in params["addr_exclude"]:
        s = str(e).strip()
        if s.startswith("0x") and s.lower() == addr_lower:
            return True
    return False


def isgood_evm_token(addr):
    """Same include/exclude rules as Solana ``isgood_token``, using ``evm_tokens.csv`` (lowercase 0x)."""
    if not addr:
        return False
    a = addr.lower()
    if a not in evm_tokens:
        return False
    if _evm_addr_excluded(a):
        return False
    sym = evm_tokens[a].lower()
    for i in params["include"]:
        if i.lower() in sym and sym not in params["exclude"]:
            return True
    return False


def _lp_fee_fraction(fee_raw):
    if fee_raw is None:
        return 0.0
    return int(fee_raw) / _FEE_SCALE


def _tvl_usd(pool):
    raw = _float_str(pool.get("totalValueLockedUSD"))
    if raw is None:
        return None
    if raw < 0 or raw > _MAX_SANE_TVL_USD:
        return None
    return raw


def _fetch_pools_paginated(subgraph_url, page_size, max_pages, t_fetch_start):
    out = []
    min_tvl_usd = 0 if args.disable_tvl_limit else float(params["tvl_min"] * 1000)
    for page in range(max_pages):
        body = _post_gql_with_retry(
            subgraph_url,
            {"query": _POOLS_QUERY, "variables": {"first": page_size, "skip": page * page_size}},
        )
        batch = (body.get("data") or {}).get("pools") or []
        if not batch:
            break
        out.extend(batch)
        _log(
            f"  pools page {page + 1}: +{len(batch)} (total {len(out)}, "
            f"{time.perf_counter() - t_fetch_start:.1f}s)"
        )
        if min_tvl_usd > 0:
            last = _tvl_usd(batch[-1])
            if last is not None and last <= min_tvl_usd:
                _log(
                    f"  stopping early: last pool TVL {last:,.0f} ≤ min {min_tvl_usd:,.0f} "
                    "(TVL sort desc)"
                )
                break
        if len(batch) < page_size:
            break
    return out


def _fetch_day_data_batched(subgraph_url, pool_ids, date_gte, batch_size, page_size):
    page_size = min(int(page_size), _MAX_DAY_DATA_FIRST)
    rows = []
    for i in range(0, len(pool_ids), batch_size):
        chunk = pool_ids[i : i + batch_size]
        skip = 0
        while True:
            body = _post_gql_with_retry(
                subgraph_url,
                {
                    "query": _DAY_DATA_QUERY,
                    "variables": {
                        "pools": chunk,
                        "dateGte": date_gte,
                        "first": page_size,
                        "skip": skip,
                    },
                },
            )
            part = (body.get("data") or {}).get("poolDayDatas") or []
            rows.extend(part)
            if len(part) < page_size:
                break
            skip += page_size
            time.sleep(0.02)
        time.sleep(0.03)
    return rows


def _aggregate_day_fees(day_rows, today_start, days_back):
    """Sum feesUSD for each pool over the last ``days_back`` UTC calendar days (inclusive)."""
    cutoff = today_start - (days_back - 1) * _DAY
    sums = defaultdict(float)
    vols = defaultdict(float)
    for r in day_rows:
        pid = (r.get("pool") or {}).get("id")
        if not pid:
            continue
        pid = pid.lower()
        try:
            d = int(r["date"])
        except (TypeError, ValueError):
            continue
        if d < cutoff:
            continue
        sums[pid] += float(r.get("feesUSD") or 0)
        vols[pid] += float(r.get("volumeUSD") or 0)
    return sums, vols


def _annualized_fee_apr(fees_sum, tvl, window_days):
    if tvl is None or tvl <= 0 or window_days <= 0:
        return None
    if fees_sum <= 0:
        return 0.0
    return (fees_sum / tvl) * (365.0 / window_days)


def _pool_reject_reason_kitten(pool, fees7, fees30, vol7, vol30):
    min_tvl = 0 if args.disable_tvl_limit else params["tvl_min"] * 1000
    tvl = _tvl_usd(pool)
    if tvl is None:
        return "missing_tvl"

    y7 = _annualized_fee_apr(fees7, tvl, 7)
    y30 = _annualized_fee_apr(fees30, tvl, 30)
    if y7 is None or y30 is None:
        return "missing_stats"

    y_min = min(y7, y30)
    if y_min <= params["apr_min"] / 100 or y_min >= params["apr_max"] / 100:
        return "apr_out_of_range"

    if tvl <= min_tvl:
        return "tvl_below_min"

    t0 = (pool.get("token0") or {}).get("id", "").lower()
    t1 = (pool.get("token1") or {}).get("id", "").lower()
    if not t0 or not t1:
        return "missing_tokens"

    if not (isgood_evm_token(t0) and isgood_evm_token(t1)):
        return "token_not_allowed"

    return None


def pool_dict_kitten(pool, fees7, fees30, vol7, vol30):
    tvl = _tvl_usd(pool)
    y7 = _annualized_fee_apr(fees7, tvl, 7)
    y30 = _annualized_fee_apr(fees30, tvl, 30)
    period = "7d" if y7 < y30 else "30d"
    y = y7 if period == "7d" else y30
    vol = vol7 if period == "7d" else vol30

    t0 = pool.get("token0") or {}
    t1 = pool.get("token1") or {}
    a0, a1 = t0.get("id", "").lower(), t1.get("id", "").lower()
    sym_a = t0.get("symbol") or evm_tokens.get(a0, "?")
    sym_b = t1.get("symbol") or evm_tokens.get(a1, "?")

    return {
        "platform": "KittenSwap",
        "pool": f"{sym_a}-{sym_b}",
        "apr": y,
        "fee": _lp_fee_fraction(pool.get("fee")),
        "tvl": tvl,
        "volume": vol if vol is not None else 0.0,
        "week_or_month": period,
        "tokenA": a0,
        "tokenB": a1,
        "symbolA": sym_a,
        "symbolB": sym_b,
        "address": pool.get("id", "").lower(),
        "kitten_apr_note": (
            "APR is swap fees / TVL (annualized); most fees go to veKITTEN holders, not LPs."
        ),
    }


def fetch_kittenswap_pools():
    subgraph_url = (params.get("kittenswap_subgraph_url") or "").strip()
    if not subgraph_url:
        raise RuntimeError(
            "kittenswap_subgraph_url is empty in parameters.yaml; set it to the KittenSwap "
            "Algebra analytics subgraph (Goldsky cl-analytics-prod URL)."
        )

    page_size = int(params.get("kittenswap_pool_page_size") or 500)
    max_pages = int(params.get("kittenswap_max_pool_pages") or 30)
    batch_size = int(params.get("kittenswap_pool_day_batch_size") or 40)
    day_page = int(params.get("kittenswap_pool_day_page_size") or 1000)

    _log(
        f"Fetching KittenSwap (HyperEVM) pools: POST {subgraph_url[:70]}… "
        f"(page_size={page_size}, max_pages={max_pages})"
    )
    t0 = time.perf_counter()
    raw_pools = _fetch_pools_paginated(subgraph_url, page_size, max_pages, t0)
    if not raw_pools:
        raise RuntimeError("KittenSwap subgraph returned no pools.")

    pool_ids = [p["id"].lower() for p in raw_pools]
    today_start = _utc_day_start(time.time())
    date_gte = today_start - 35 * _DAY
    _log(
        f"Fetching poolDayData (batches of {batch_size}, date_gte={date_gte}) …"
    )
    day_rows = _fetch_day_data_batched(
        subgraph_url, pool_ids, date_gte, batch_size, day_page
    )

    fees7, vol7 = _aggregate_day_fees(day_rows, today_start, 7)
    fees30, vol30 = _aggregate_day_fees(day_rows, today_start, 30)

    reasons = Counter()
    pools = []
    for p in raw_pools:
        pid = p["id"].lower()
        r = _pool_reject_reason_kitten(
            p, fees7.get(pid, 0.0), fees30.get(pid, 0.0), vol7.get(pid, 0.0), vol30.get(pid, 0.0)
        )
        if r is None:
            pools.append(
                pool_dict_kitten(
                    p,
                    fees7.get(pid, 0.0),
                    fees30.get(pid, 0.0),
                    vol7.get(pid, 0.0),
                    vol30.get(pid, 0.0),
                )
            )
        else:
            reasons[r] += 1

    _log(
        f"Filtering: {len(pools)} passed, {len(raw_pools) - len(pools)} rejected "
        f"({time.perf_counter() - t0:.1f}s total fetch+filter)"
    )
    if not args.quiet and reasons:
        top = ", ".join(f"{k}={reasons[k]}" for k in sorted(reasons.keys()))
        _log(f"  rejections: {top}")

    if args.filter:
        before = len(pools)
        pools = pool_filter(pools)
        _log(f"Symbol filter {args.filter!r}: {len(pools)} pools (was {before})")

    return pools


def get_kittenswap_pools():
    return fetch_kittenswap_pools()


def main():
    pools = get_kittenswap_pools()
    pools.sort(key=my_key(), reverse=True)
    for p in pools[: args.display_limit]:
        pool_print(p)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# coding: utf-8

"""
Meteora DLMM and DAMM v2 pools via official Data APIs (see https://docs.meteora.ag/).

fee_tvl_ratio for a window is (fees_usd / tvl_usd) * 100 — i.e. fee income as a percent of TVL
over that window, not an annualized APR. We simple-annualize with
  (ratio / 100) * (365 * 24 / window_hours)
so 12h and 24h are comparable. farm_apr is treated as annual APR in percent points (e.g. 8.5 → 8.5%%)
and added as a decimal. No true 7d/30d series; we gate on min(annualized 12h, annualized 24h) fee
APR plus farm. base_fee_pct is trading fee percent (0.3 = 0.3%%) → divide by 100 for pool_print.
"""

from collections import Counter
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

_WINDOW_A = "12h"
_WINDOW_B = "24h"
_WINDOW_HOURS = {"12h": 12.0, "24h": 24.0}
_DEFAULT_PAGE_SIZE = 1000


def _farm_annual_decimal(pool):
    """
    Incentives APR from API; treated as annualized percent points (Raydium-style), e.g. 12.5 → 12.5%%.
    """
    x = _float_str(pool.get("farm_apr"))
    if x is None or x <= 0:
        return 0.0
    return x / 100.0


def _fee_tvl_ratio_pct(pool, window):
    """Raw API value: 100 * fees_usd / tvl_usd over the window (percent of TVL, not annual APR)."""
    block = pool.get("fee_tvl_ratio") or {}
    return _float_str(block.get(window))


def _fee_apr_annualized_decimal(pool, window):
    """
    Simple annualized fee APR as decimal (0.12 == 12%%) from fee_tvl_ratio for that window.
    """
    ratio_pct = _fee_tvl_ratio_pct(pool, window)
    if ratio_pct is None:
        return None
    hrs = _WINDOW_HOURS.get(window)
    if not hrs:
        return None
    period_yield = ratio_pct / 100.0
    return period_yield * (365.0 * 24.0 / hrs)


def _total_apr_decimal(pool, window):
    """Annualized fee APR + farm APR (both as decimals for pool_print)."""
    base = _fee_apr_annualized_decimal(pool, window)
    if base is None:
        return None
    return base + _farm_annual_decimal(pool)


def _volume_usd(pool, window):
    block = pool.get("volume") or {}
    return _float_str(block.get(window))


def _trading_fee_decimal(pool):
    pc = pool.get("pool_config") or {}
    raw = pc.get("base_fee_pct")
    if raw is None:
        return 0.0
    return float(raw) / 100.0


def _token_pair(pool):
    tx = pool.get("token_x") or {}
    ty = pool.get("token_y") or {}
    ax, ay = tx.get("address"), ty.get("address")
    if not ax or not ay:
        return None, None, None, None
    sx = tx.get("symbol") or tokens.get(ax, "?")
    sy = ty.get("symbol") or tokens.get(ay, "?")
    return ax, ay, sx, sy


def _apr_breakdown_note(pool, window, farm_dec_annual):
    if farm_dec_annual <= 1e-14:
        return None
    fee_annual = _fee_apr_annualized_decimal(pool, window)
    if fee_annual is None:
        return None
    fp = fee_annual * 100.0
    rp = farm_dec_annual * 100.0
    return f"APR is {fp:.1f}% fee + {rp:.1f}% farm"


def _fetch_datapi_pools(label, api_base, min_tvl_usd):
    base = api_base.rstrip("/")
    url = f"{base}/pools"
    out = []
    page = 1
    page_size = int(params.get("meteora_page_size") or _DEFAULT_PAGE_SIZE)
    page_size = max(1, min(page_size, 1000))
    max_pages_raw = params.get("meteora_max_pages")
    max_pages = int(max_pages_raw) if max_pages_raw is not None else 250
    max_pages = max(1, max_pages)

    hint = f", early-stop when last row tvl ≤ {min_tvl_usd:g} USD" if min_tvl_usd > 0 else ""
    _log(
        f"Fetching {label}: GET {url} (page_size={page_size}, max_pages={max_pages}, "
        f"sort tvl desc{hint}) …"
    )
    t0 = time.perf_counter()
    total_pages = None
    while True:
        q = {
            "page": page,
            "page_size": page_size,
            "sort_key": "tvl",
            "order_by": "desc",
        }
        body = _fetch_json_with_retry(url, q)
        if not isinstance(body, dict):
            raise RuntimeError(f"{label}: expected JSON object, got {type(body)}")
        batch = body.get("data") or []
        total_pages = body.get("pages")
        out.extend(batch)
        elapsed = time.perf_counter() - t0
        _log(f"  page {page}: +{len(batch)} pools (total {len(out)}, {elapsed:.1f}s)")

        if min_tvl_usd > 0 and batch:
            last_tvl = _float_str(batch[-1].get("tvl"))
            if last_tvl is not None and last_tvl <= min_tvl_usd:
                _log(
                    f"  stopping early: last pool tvl {last_tvl:,.0f} ≤ "
                    f"min {min_tvl_usd:,.0f}"
                )
                break

        if not batch:
            break
        if page >= max_pages:
            _log(f"  stopping at meteora_max_pages ({max_pages})")
            break
        if total_pages is not None and page >= total_pages:
            break
        page += 1
        time.sleep(0.05)

    _log(f"{label} fetch done: {len(out)} pools in {time.perf_counter() - t0:.1f}s")
    return out


def _pool_reject_reason_meteora(pool):
    min_tvl = 0 if args.disable_tvl_limit else params["tvl_min"] * 1000

    y_a = _total_apr_decimal(pool, _WINDOW_A)
    y_b = _total_apr_decimal(pool, _WINDOW_B)
    if y_a is None or y_b is None:
        return "missing_stats"

    if pool.get("is_blacklisted"):
        return "blacklisted"

    mint_a, mint_b, _, _ = _token_pair(pool)
    if not mint_a or not mint_b:
        return "missing_mints"

    tvl = _float_str(pool.get("tvl"))
    if tvl is None:
        return "missing_tvl"

    y_min = min(y_a, y_b)
    if y_min <= params["apr_min"] / 100 or y_min >= params["apr_max"] / 100:
        return "apr_out_of_range"

    if tvl <= min_tvl:
        return "tvl_below_min"

    if not (isgood_token(mint_a) and isgood_token(mint_b)):
        return "token_not_allowed"

    return None


def _pool_display_name(pool, kind):
    name = (pool.get("name") or "?-?").strip()
    if kind == "dlmm":
        pc = pool.get("pool_config") or {}
        bs = pc.get("bin_step")
        if bs is not None:
            return f"{name} (bin {bs})"
    return name


def pool_dict_meteora(pool, platform_label, kind):
    y_a = _total_apr_decimal(pool, _WINDOW_A)
    y_b = _total_apr_decimal(pool, _WINDOW_B)
    period = _WINDOW_A if y_a < y_b else _WINDOW_B
    y = y_a if period == _WINDOW_A else y_b
    vol = _volume_usd(pool, period)
    tvl = _float_str(pool.get("tvl"))
    mint_a, mint_b, sym_a, sym_b = _token_pair(pool)
    farm_dec = _farm_annual_decimal(pool)

    out = {
        "platform": platform_label,
        "pool": _pool_display_name(pool, kind),
        "apr": y,
        "fee": _trading_fee_decimal(pool),
        "tvl": tvl,
        "volume": vol if vol is not None else 0.0,
        "week_or_month": period,
        "tokenA": mint_a,
        "tokenB": mint_b,
        "symbolA": sym_a,
        "symbolB": sym_b,
        "address": pool.get("address"),
    }
    note = _apr_breakdown_note(pool, period, farm_dec)
    if note:
        out["pcs_apr_breakdown"] = note
    if kind == "dlmm":
        pc = pool.get("pool_config") or {}
        if pc.get("bin_step") is not None:
            out["meteora_bin_step"] = pc.get("bin_step")
    return out


def _process_raw(raw, platform_label, kind, label_for_log):
    reasons = Counter()
    pools = []
    for p in raw:
        r = _pool_reject_reason_meteora(p)
        if r is None:
            pools.append(pool_dict_meteora(p, platform_label, kind))
        else:
            reasons[r] += 1
    _log(
        f"{label_for_log} filtering: {len(pools)} passed, {len(raw) - len(pools)} rejected"
    )
    if not args.quiet and reasons:
        top = ", ".join(f"{k}={reasons[k]}" for k in sorted(reasons.keys()))
        _log(f"  rejections: {top}")
    return pools


def get_meteora_pools():
    t0 = time.perf_counter()
    min_tvl_usd = 0 if args.disable_tvl_limit else float(params["tvl_min"] * 1000)

    dlmm_base = (params.get("meteora_dlmm_api_base") or "").strip()
    damm_base = (params.get("meteora_damm_v2_api_base") or "").strip()
    enable_damm = bool(params.get("meteora_enable_damm_v2", True))

    all_pools = []

    if dlmm_base:
        raw_dlmm = _fetch_datapi_pools("Meteora DLMM", dlmm_base, min_tvl_usd)
        all_pools.extend(
            _process_raw(raw_dlmm, "Meteora DLMM", "dlmm", "Meteora DLMM")
        )
    else:
        _log("Skipping Meteora DLMM (meteora_dlmm_api_base empty)")

    if enable_damm and damm_base:
        raw_damm = _fetch_datapi_pools("Meteora DAMM v2", damm_base, min_tvl_usd)
        all_pools.extend(
            _process_raw(raw_damm, "Meteora DAMM", "damm", "Meteora DAMM v2")
        )
    elif enable_damm and not damm_base:
        _log("Skipping Meteora DAMM v2 (meteora_damm_v2_api_base empty)")

    if args.filter:
        before = len(all_pools)
        all_pools = pool_filter(all_pools)
        _log(f"Symbol filter {args.filter!r}: {len(all_pools)} pools (was {before})")

    _log(f"Meteora total (fetch+filter): {time.perf_counter() - t0:.1f}s")
    return all_pools


def main():
    pools = get_meteora_pools()
    pools.sort(key=my_key(), reverse=True)
    for p in pools[: args.display_limit]:
        pool_print(p)


if __name__ == "__main__":
    main()

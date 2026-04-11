#!/usr/bin/env python3
# coding: utf-8

"""
HyperSwap V2/V3 pools on HyperEVM via DeFi Llama Yields API (https://defillama.com/docs/api).

Rows use project hyperswap-v2 / hyperswap-v3 and chain \"Hyperliquid L1\" in Llama’s taxonomy.
Llama often omits apyReward; we merge Merkl LIVE campaign APR (xSWAP, etc.) by matching sorted
underlying token addresses and fee tier from poolMeta. Totals used for gating and display add
fee (Llama) + rewards (Llama apyReward and/or Merkl). A fee + rewards note uses the same key as
PancakeSwap (pcs_apr_breakdown). Pool id in Llama is a UUID; verbose output lists EVM token 0xs.
"""

from collections import Counter
import re
import time

from config import args, params

from orca_pools import (
    my_key,
    pool_filter,
    pool_print,
    _fetch_json_with_retry,
    _float_str,
    _log,
)

_LLAMA_ADDR_PREFIX = "llama:"
_HYPERSWAP_PROJECTS = frozenset({"hyperswap-v2", "hyperswap-v3"})
_LLAMA_CHAIN = "Hyperliquid L1"
_MERKL_OPPORTUNITIES_URL = "https://api.merkl.xyz/v4/opportunities"
_MERKL_PAGE_ITEMS = 100
_REWARD_PCT_EPS = 1e-9


def _apy_pct_to_decimal(raw):
    if raw is None:
        return None
    return float(raw) / 100.0


def _parse_pool_meta_fee(meta):
    if meta is None:
        return 0.0
    m = re.search(r"([\d.]+)\s*%", str(meta))
    if not m:
        return 0.0
    return float(m.group(1)) / 100.0


def _fee_tier_pct_from_text(text):
    """Pool fee as percent points, e.g. '0.05%' -> 0.05, for matching Llama poolMeta to Merkl."""
    if text is None:
        return None
    m = re.search(r"([\d.]+)\s*%", str(text))
    if not m:
        return None
    return float(m.group(1))


def _underlying_pair_key(underlying_tokens):
    if not isinstance(underlying_tokens, list) or len(underlying_tokens) < 2:
        return None
    a = str(underlying_tokens[0]).strip().lower()
    b = str(underlying_tokens[1]).strip().lower()
    if not a.startswith("0x") or not b.startswith("0x"):
        return None
    return tuple(sorted((a, b)))


def _merkl_reward_symbols(opp):
    out = []
    seen = set()
    rr = opp.get("rewardsRecord") or {}
    for b in rr.get("breakdowns") or []:
        tok = (b or {}).get("token") or {}
        sym = (tok.get("symbol") or tok.get("displaySymbol") or "").strip()
        if sym and sym not in seen:
            seen.add(sym)
            out.append(sym)
    return out


def fetch_merkl_hyperswap_index():
    """
    Map (sorted_token_pair, fee_tier_pct) -> {apr, symbols} from Merkl LIVE campaigns.
    apr is reward APY in percent points (same unit as Llama apy fields).
    """
    protocol = (params.get("hyperswap_merkl_protocol_id") or "hyperswap").strip()
    index = {}
    page = 0
    _log(
        f"Fetching Merkl opportunities: {_MERKL_OPPORTUNITIES_URL} "
        f"(mainProtocolId={protocol!r}, status=LIVE) …"
    )
    t0 = time.perf_counter()
    while True:
        q = {
            "mainProtocolId": protocol,
            "status": "LIVE",
            "items": _MERKL_PAGE_ITEMS,
            "page": page,
        }
        batch = _fetch_json_with_retry(_MERKL_OPPORTUNITIES_URL, q)
        if not isinstance(batch, list) or not batch:
            break
        for opp in batch:
            if not isinstance(opp, dict):
                continue
            toks = opp.get("tokens") or []
            addrs = sorted(
                str(t.get("address") or "").strip().lower()
                for t in toks
                if isinstance(t, dict) and t.get("address")
            )
            if len(addrs) != 2:
                continue
            fee_pct = _fee_tier_pct_from_text(opp.get("name"))
            if fee_pct is None:
                continue
            key = (tuple(addrs), round(fee_pct, 6))
            apr = float(opp.get("apr") or 0.0)
            syms = _merkl_reward_symbols(opp)
            prev = index.get(key)
            if prev is None or apr > prev["apr"]:
                index[key] = {"apr": apr, "symbols": syms}
        if len(batch) < _MERKL_PAGE_ITEMS:
            break
        page += 1
        time.sleep(0.05)

    _log(f"Merkl index: {len(index)} pool keys in {time.perf_counter() - t0:.1f}s")
    return index


def _llama_reward_token_labels(row):
    raw = row.get("rewardTokens")
    if not isinstance(raw, list) or not raw:
        return []
    out = []
    for x in raw:
        if not x:
            continue
        s = str(x).strip()
        if s.startswith("0x") and len(s) > 10:
            out.append(f"{s[:6]}…{s[-4:]}")
        else:
            out.append(s)
    return out


def _merkl_lookup(row, merkl_index):
    if not merkl_index:
        return None
    ut = row.get("underlyingTokens") or []
    pair = _underlying_pair_key(ut)
    if not pair:
        return None
    meta = row.get("poolMeta")
    fee_pct = _fee_tier_pct_from_text(meta)
    if fee_pct is None:
        return None
    key = (pair, round(fee_pct, 6))
    return merkl_index.get(key)


def _fee_and_reward_pct_points(row, merkl_index):
    """
    Return (fee_pct_points, reward_pct_points, reward_label_symbols) for breakdown display.
    Total current APY (percent points) = fee + reward when Llama does not already bundle rewards.
    """
    base_fee = float(row.get("apyBase") if row.get("apyBase") is not None else row.get("apy") or 0.0)
    rew_llama = float(row.get("apyReward") or 0.0)
    merkl_hit = _merkl_lookup(row, merkl_index)
    rew_merkl = float(merkl_hit["apr"]) if merkl_hit else 0.0
    symbols_merkl = list(merkl_hit["symbols"]) if merkl_hit else []
    symbols_llama = _llama_reward_token_labels(row)

    if rew_llama > _REWARD_PCT_EPS:
        fee_part = float(row.get("apyBase") if row.get("apyBase") is not None else 0.0)
        if fee_part <= _REWARD_PCT_EPS:
            fee_part = max(float(row.get("apy") or 0.0) - rew_llama, 0.0)
        labels = symbols_llama or symbols_merkl
        return fee_part, rew_llama, labels

    reward_pct = rew_merkl
    fee_part = base_fee
    return fee_part, reward_pct, symbols_merkl


def _total_apy_pct_points_current(row, merkl_index):
    fee_pt, rew_pt, _ = _fee_and_reward_pct_points(row, merkl_index)
    rew_llama = float(row.get("apyReward") or 0.0)
    if rew_llama > _REWARD_PCT_EPS:
        return float(row.get("apy") or 0.0)
    return fee_pt + rew_pt


def _total_apy_pct_points_mean30(row, merkl_index):
    _, rew_pt, _ = _fee_and_reward_pct_points(row, merkl_index)
    mean30 = float(row.get("apyMean30d") or 0.0)
    rew_llama = float(row.get("apyReward") or 0.0)
    if rew_llama > _REWARD_PCT_EPS:
        return mean30 + rew_llama
    return mean30 + rew_pt


def _apr_breakdown_note(fee_pct_points, reward_pct_points, symbols):
    if reward_pct_points <= _REWARD_PCT_EPS:
        return None
    extra = ""
    if symbols:
        extra = f" ({', '.join(symbols)})"
    return f"APR is {fee_pct_points:.1f}% fee + {reward_pct_points:.1f}% rewards{extra}"


def _evm_risk_set():
    raw = params.get("evm_risk_include") or []
    return {str(a).strip().lower() for a in raw if a}


def _addr_excluded(addr):
    if not addr:
        return False
    a = str(addr).strip().lower()
    ex = {str(x).strip().lower() for x in (params.get("addr_exclude") or []) if x}
    return a in ex


def _leg_allowed_symbol(sym_part, addr):
    """Single ticker leg: same include/exclude spirit as Orca, plus WHYPE/wHYPE hint."""
    sym = (sym_part or "").strip()
    if not sym:
        return False
    sym_l = sym.lower()
    ex_l = {str(x).lower() for x in (params.get("exclude") or [])}
    if sym_l in ex_l:
        return False
    if _addr_excluded(addr):
        return False

    evm_risk = _evm_risk_set()
    a = (addr or "").strip().lower()
    if a and a in evm_risk and not args.risk_off:
        return True

    if "hype" in sym_l or "whype" in sym_l:
        return True

    for i in params.get("include") or []:
        if i is None:
            continue
        if str(i).lower() in sym_l and sym_l not in ex_l and not _addr_excluded(addr):
            return True
    return False


def isgood_hyperswap_pair(symbol, token0, token1):
    """
    EVM pairs are not in tokens.csv. Two-leg symbols: both legs must pass.
    Multi-hyphen (rare): full-string include pass; each segment must not be in exclude.
    """
    sym = symbol or ""
    t0 = (token0 or "").strip().lower()
    t1 = (token1 or "").strip().lower()
    evm_risk = _evm_risk_set()

    def risk_ok(addr):
        return bool(addr) and addr in evm_risk and not args.risk_off

    parts = sym.split("-")
    if len(parts) == 2:
        a, b = parts[0].strip(), parts[1].strip()
        ok_a = _leg_allowed_symbol(a, t0)
        ok_b = _leg_allowed_symbol(b, t1)
        if risk_ok(t0):
            ok_a = True
        if risk_ok(t1):
            ok_b = True
        return ok_a and ok_b

    # Rare tickers like H-ACC-WHYPE: require an include hit on the full string; segments not excluded.
    s_low = sym.lower()
    ex_l = {str(x).lower() for x in (params.get("exclude") or [])}
    for seg in parts:
        if seg.strip().lower() in ex_l:
            return False
    if _addr_excluded(t0) or _addr_excluded(t1):
        return False
    if risk_ok(t0) or risk_ok(t1):
        return any(str(i).lower() in s_low for i in (params.get("include") or []) if i)
    if "hype" in s_low or "whype" in s_low:
        return any(str(i).lower() in s_low for i in (params.get("include") or []) if i)
    return any(str(i).lower() in s_low for i in (params.get("include") or []) if i)


def fetch_all_hyperswap_pools():
    url = (params.get("hyperswap_yields_url") or "https://yields.llama.fi/pools").strip()
    _log(f"Fetching HyperSwap (Llama yields): GET {url} …")
    t0 = time.perf_counter()
    body = _fetch_json_with_retry(url, {})
    if not isinstance(body, dict):
        raise RuntimeError(f"HyperSwap yields: expected JSON object, got {type(body)}")
    rows = body.get("data")
    if not isinstance(rows, list):
        raise RuntimeError(f"HyperSwap yields: missing data list: {body!r}")
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("project") not in _HYPERSWAP_PROJECTS:
            continue
        if row.get("chain") != _LLAMA_CHAIN:
            continue
        out.append(row)
    _log(f"Fetch done: {len(out)} HyperSwap rows in {time.perf_counter() - t0:.1f}s")
    return out


def _platform_label(project):
    if project == "hyperswap-v2":
        return "HyperSwap V2"
    if project == "hyperswap-v3":
        return "HyperSwap V3"
    return "HyperSwap"


def _pool_reject_reason(row, merkl_index):
    min_tvl = 0 if args.disable_tvl_limit else params["tvl_min"] * 1000

    if row.get("apy") is None or row.get("apyMean30d") is None:
        return "missing_stats"

    t_cur = _total_apy_pct_points_current(row, merkl_index)
    t_30 = _total_apy_pct_points_mean30(row, merkl_index)
    y_cur = _apy_pct_to_decimal(t_cur)
    y_30 = _apy_pct_to_decimal(t_30)
    if y_cur is None or y_30 is None:
        return "missing_stats"

    ut = row.get("underlyingTokens") or []
    if not isinstance(ut, list) or len(ut) < 2:
        return "missing_mints"
    token0, token1 = str(ut[0]).strip().lower(), str(ut[1]).strip().lower()

    tvl = _float_str(row.get("tvlUsd"))
    if tvl is None:
        return "missing_tvl"

    y_min = min(y_cur, y_30)
    if y_min <= params["apr_min"] / 100 or y_min >= params["apr_max"] / 100:
        return "apr_out_of_range"

    if tvl <= min_tvl:
        return "tvl_below_min"

    sym = row.get("symbol") or ""
    if not isgood_hyperswap_pair(sym, token0, token1):
        return "token_not_allowed"

    return None


def pool_dict_hyperswap(row, merkl_index):
    t_cur = _total_apy_pct_points_current(row, merkl_index)
    t_30 = _total_apy_pct_points_mean30(row, merkl_index)
    y_cur = _apy_pct_to_decimal(t_cur)
    y_30 = _apy_pct_to_decimal(t_30)
    period = "week" if y_cur < y_30 else "month"
    y = y_cur if period == "week" else y_30
    vol = _float_str(row.get("volumeUsd7d"))
    tvl = _float_str(row.get("tvlUsd"))
    ut = row.get("underlyingTokens") or []
    token0, token1 = ut[0], ut[1]
    sym = row.get("symbol") or "?-?"
    parts = sym.split("-", 1)
    if len(parts) == 2:
        symbol_a, symbol_b = parts[0].strip(), parts[1].strip()
    else:
        symbol_a, symbol_b = "?", "?"

    pid = row.get("pool")
    addr = f"{_LLAMA_ADDR_PREFIX}{pid}" if pid else _LLAMA_ADDR_PREFIX

    fee_pt, rew_pt, sym_labels = _fee_and_reward_pct_points(row, merkl_index)
    note = _apr_breakdown_note(fee_pt, rew_pt, sym_labels)

    out = {
        "platform": _platform_label(row.get("project")),
        "pool": sym,
        "apr": y,
        "fee": _parse_pool_meta_fee(row.get("poolMeta")),
        "tvl": tvl,
        "volume": vol if vol is not None else 0.0,
        "week_or_month": period,
        "tokenA": token0,
        "tokenB": token1,
        "symbolA": symbol_a,
        "symbolB": symbol_b,
        "address": addr,
    }
    if note:
        out["pcs_apr_breakdown"] = note
    return out


def get_hyperswap_pools():
    t0 = time.perf_counter()
    merkl_index = fetch_merkl_hyperswap_index()
    raw = fetch_all_hyperswap_pools()
    t1 = time.perf_counter()

    reasons = Counter()
    pools = []
    for row in raw:
        r = _pool_reject_reason(row, merkl_index)
        if r is None:
            pools.append(pool_dict_hyperswap(row, merkl_index))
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
    pools = get_hyperswap_pools()
    pools.sort(key=my_key(), reverse=True)
    for p in pools[: args.display_limit]:
        pool_print(p)


if __name__ == "__main__":
    main()

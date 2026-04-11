#!/usr/bin/env python3
# coding: utf-8

import sys
import time

from config import args, params, normalize_pool_providers
from orca_pools import get_orca_pools, pool_print, my_key
from raydium_pools import get_rayd_pools
from pancakeswap_pools import get_pancakeswap_pools
from hyperswap_pools import get_hyperswap_pools
from meteora_pools import get_meteora_pools
from tokenlist import token_list_age, get_tokenlist


def _log(msg):
    if not args.quiet:
        print(msg, file=sys.stderr, flush=True)


_FETCHERS = {
    "orca": ("Orca", get_orca_pools),
    "raydium": ("Raydium", get_rayd_pools),
    "pancakeswap": ("PancakeSwap Solana", get_pancakeswap_pools),
    "hyperswap": ("HyperSwap", get_hyperswap_pools),
    "meteora": ("Meteora", get_meteora_pools),
}


def main():
    age = token_list_age()
    if age > 7:
        print('The token list was updated more than a week ago. It is being updtated now...')
        t0 = time.perf_counter()
        get_tokenlist()
        _log(f"Token list step finished in {time.perf_counter() - t0:.1f}s")
    else:
        _log(f"Using tokens.csv (age {age:.1f} days, refresh if > 7 days)")

    yaml_raw = params.get("pool_provider")
    spec = args.pool_provider if args.pool_provider is not None else yaml_raw
    try:
        providers = normalize_pool_providers(spec)
    except ValueError as e:
        print(f"pool_provider: {e}", file=sys.stderr)
        sys.exit(1)

    if args.pool_provider is not None and not args.quiet:
        _log(f"pool_provider: CLI {args.pool_provider!r} (YAML had {yaml_raw!r})")
    _log(f"Pool providers: {' + '.join(providers)}")

    t0 = time.perf_counter()
    pools = []
    parts = []
    for pid in providers:
        label, fn = _FETCHERS[pid]
        _log(f"Fetching {label} …")
        chunk = fn()
        pools.extend(chunk)
        parts.append(f"{len(chunk)} {label.split()[0]}")

    _log(f"Merged {' + '.join(parts)} → {len(pools)} pools")
    _log(f"Sorting {len(pools)} pools …")
    pools.sort(key=my_key(), reverse=True)
    shown = min(len(pools), args.display_limit)
    for p in pools[: args.display_limit]:
        pool_print(p)

    _log(f"Displayed {shown} pool(s) in {time.perf_counter() - t0:.1f}s (limit -d {args.display_limit})")
    if not pools and not args.quiet:
        print(
            "No pools matched your filters. Try --disable-tvl-limit, adjust apr_min/tvl_min in "
            "parameters.yaml, or widen token include lists.",
            file=sys.stderr,
        )


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
# coding: utf-8

import sys
import time

from config import args, params
from orca_pools import get_orca_pools, pool_print, my_key
from raydium_pools import get_rayd_pools
from tokenlist import token_list_age, get_tokenlist


def _log(msg):
    if not args.quiet:
        print(msg, file=sys.stderr, flush=True)


def main():
    age = token_list_age()
    if age > 7:
        print('The token list was updated more than a week ago. It is being updtated now...')
        t0 = time.perf_counter()
        get_tokenlist()
        _log(f"Token list step finished in {time.perf_counter() - t0:.1f}s")
    else:
        _log(f"Using tokens.csv (age {age:.1f} days, refresh if > 7 days)")

    yaml_provider = (params.get("pool_provider") or "orca").strip().lower()
    if args.pool_provider:
        provider = args.pool_provider.strip().lower()
        if provider != yaml_provider and not args.quiet:
            _log(f"pool_provider: CLI {provider!r} (overrides YAML {yaml_provider!r})")
    else:
        provider = yaml_provider
    t0 = time.perf_counter()
    if provider in ("both", "all"):
        _log("Pool providers: Orca + Raydium")
        orca_list = get_orca_pools()
        rayd_list = get_rayd_pools()
        pools = orca_list + rayd_list
        _log(f"Merged {len(orca_list)} Orca + {len(rayd_list)} Raydium → {len(pools)} pools")
    elif provider == "raydium":
        _log("Pool provider: Raydium (CLMM list-v2)")
        pools = get_rayd_pools()
    else:
        _log("Pool provider: Orca")
        pools = get_orca_pools()
    _log(f"Sorting {len(pools)} pools …")
    pools.sort(key=my_key(), reverse=True)
    shown = min(len(pools), args.display_limit)
    for p in pools[:args.display_limit]:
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
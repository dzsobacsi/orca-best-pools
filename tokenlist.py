import os
import sys
import time

import pandas as pd
import requests

from config import args, params


def _log(msg):
    if not args.quiet:
        print(msg, file=sys.stderr, flush=True)


def token_list_age(filename='tokens.csv'):
    if not os.path.exists(filename):
        return 99999999
    current_time = time.time()
    modification_time = os.path.getmtime(filename)
    age_in_days = (current_time - modification_time) / 86400
    return age_in_days


def _fetch_tokens_page(url, query):
    delay = 1.0
    for _ in range(6):
        r = requests.get(url, params=query, timeout=60)
        if r.status_code == 429:
            time.sleep(delay)
            delay = min(delay * 2, 32.0)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("rate limited fetching tokens")


def get_tokenlist():
    base = params["orca_api_base"].rstrip("/")
    url = f"{base}/tokens"

    _log(f"Fetching token list: GET {url} (size=3000 per page) …")
    t0 = time.perf_counter()
    by_address = {}
    next_cursor = None
    page_idx = 0
    while True:
        page_idx += 1
        q = {"size": 3000, "sort_by": "volume_24h", "sort_direction": "desc"}
        if next_cursor:
            q["next"] = next_cursor
        body = _fetch_tokens_page(url, q)
        for t in body.get("data") or []:
            addr = t.get("address")
            meta = t.get("metadata") or {}
            sym = meta.get("symbol") or t.get("symbol")
            if addr and sym:
                by_address[addr] = sym
        _log(f"  tokens page {page_idx}: unique mints so far {len(by_address)} ({time.perf_counter() - t0:.1f}s)")
        next_cursor = (body.get("meta") or {}).get("cursor") or {}
        next_cursor = next_cursor.get("next")
        if not next_cursor:
            break
        time.sleep(0.05)

    _log(f"Token fetch done: {len(by_address)} raw entries in {time.perf_counter() - t0:.1f}s")

    rows = [{"symbol": s, "address": a} for a, s in by_address.items()]
    df = pd.DataFrame(rows)
    if df.empty:
        df.to_csv("tokens.csv", index=False)
        print("0 tokens were found and saved to tokens.csv.")
        return

    df = df.dropna()
    df = df[df["symbol"].apply(lambda x: isinstance(x, str) and x.isalnum() and len(x) <= 10)]

    df.to_csv("tokens.csv", index=False)
    print(f"{df.shape[0]} tokens were found and saved to tokens.csv.")


if __name__ == "__main__":
    get_tokenlist()

import yaml
import argparse
import csv

POOL_PROVIDER_IDS = frozenset({"orca", "raydium", "pancakeswap", "kittenswap"})
DEFAULT_POOL_PROVIDERS = ["orca", "raydium", "pancakeswap", "kittenswap"]


def normalize_pool_providers(raw):
    """
    Build an ordered list of provider ids from YAML or CLI.

    Accepts:
      - None → orca, raydium, pancakeswap, kittenswap
      - \"all\" → same four providers
      - \"both\" (legacy) → orca + raydium
      - a single id, e.g. \"orca\"
      - comma-separated string, e.g. \"orca,raydium\"
      - YAML list, e.g. [orca, raydium] (unquoted names become strings)

    Raises ValueError on unknown ids or empty list.
    """
    if raw is None:
        return list(DEFAULT_POOL_PROVIDERS)

    if isinstance(raw, list):
        out = []
        for x in raw:
            if x is None:
                continue
            k = str(x).strip().lower()
            if k == "all":
                return list(DEFAULT_POOL_PROVIDERS)
            if k == "both":
                return ["orca", "raydium"]
            if k not in POOL_PROVIDER_IDS:
                raise ValueError(
                    f"Unknown pool_provider entry {x!r}; "
                    f"expected one of {sorted(POOL_PROVIDER_IDS)} or 'all'"
                )
            if k not in out:
                out.append(k)
        if not out:
            raise ValueError("pool_provider list is empty")
        return out

    s = str(raw).strip().lower()
    if s == "all":
        return list(DEFAULT_POOL_PROVIDERS)
    if s == "both":
        return ["orca", "raydium"]
    if "," in s:
        parts = [p.strip() for p in s.split(",") if p.strip()]
        return normalize_pool_providers(parts)
    if s in POOL_PROVIDER_IDS:
        return [s]
    raise ValueError(
        f"Unknown pool_provider {raw!r}; use 'all', a comma-separated list, "
        f"or any of {sorted(POOL_PROVIDER_IDS)}"
    )


def load_params(file_path='parameters.yaml'):
    with open(file_path) as f:
        return yaml.safe_load(f)

def load_tokens(file_path='tokens.csv'):
    with open(file_path) as f:
        reader = csv.DictReader(f)
        return {row['address']: row['symbol'] for row in reader}


def load_evm_tokens(file_path='evm_tokens.csv'):
    """HyperEVM (0x) token allowlist for KittenSwap; same columns as tokens.csv."""
    try:
        with open(file_path) as f:
            reader = csv.DictReader(f)
            return {row['address'].lower(): row['symbol'] for row in reader if row.get('address')}
    except FileNotFoundError:
        return {}

def get_args(params):
    parser = argparse.ArgumentParser(
        description=(
            "Best Pools — Orca, Raydium, PancakeSwap (Solana) and KittenSwap (HyperEVM); "
            "default/all uses every provider."
        )
    )
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Display detailed information including pool and token addresses")
    parser.add_argument("-t", "--tvl-weighted-sort", action="store_true", 
                        help="Sort pools by log(TVL) * APR instead of just APR")
    parser.add_argument("--disable-tvl-limit", action="store_true",
                        help="Show all pools regardless of the TVL limit")
    parser.add_argument("-r", "--risk-off", action="store_true", 
                        help="List only lower risk pools")
    parser.add_argument("-f", "--filter", type=str, 
                        help="Filter pools by token symbol")
    parser.add_argument("-d", "--display-limit", type=int, 
                        default=params['default_display_limit'],
                        help="Set the maximum number of pools to display")
    parser.add_argument("-q", "--quiet", action="store_true",
                        help="Suppress fetch/processing progress messages (stderr)")
    parser.add_argument(
        "-P", "--pool-provider",
        type=str,
        default=None,
        metavar="NAMES",
        help=(
            "Comma-separated providers (orca, raydium, pancakeswap, kittenswap) or 'all' (all four). "
            "Overrides pool_provider in parameters.yaml."
        ),
    )
    return parser.parse_args()

params = load_params()
tokens = load_tokens()
evm_tokens = load_evm_tokens()
args = get_args(params)
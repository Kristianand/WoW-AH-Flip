"""Item names, cached in data/items.json so each item is looked up once."""

from __future__ import annotations

import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .api import ApiError, BlizzardApi

CACHE = Path(__file__).resolve().parent.parent / "data" / "items.json"


def load_cache() -> dict[str, dict]:
    return json.loads(CACHE.read_text()) if CACHE.exists() else {}


RANKEDBOOST_PAGE = "https://rankedboost.com/world-of-warcraft/forever/items/"
QUALITIES = {0: "POOR", 1: "COMMON", 2: "UNCOMMON", 3: "RARE", 4: "EPIC", 5: "LEGENDARY"}


def rankedboost_names(item_ids: set[int]) -> dict[int, dict]:
    """Fallback for new Forever items Blizzard's API has no data for: RankedBoost's item index.

    Its file name changes when the site updates, so it is read from the items page each time.
    Returns {} on any failure.
    """
    def get(url: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()

    try:
        page = get(RANKEDBOOST_PAGE).decode("utf-8", "replace")
        match = re.search(r'"index":"([^"]+\.json)"', page)
        if not match:
            return {}
        index = json.loads(get("https://rankedboost.com" + match.group(1).replace("\\/", "/")))
    except Exception:
        return {}
    out = {}
    for row in index.get("rows", []):
        # Rows start [item_id, name, quality, ...].
        if isinstance(row, list) and len(row) > 2 and row[0] in item_ids:
            out[row[0]] = {"name": row[1], "quality": QUALITIES.get(row[2], ""), "source": "rankedboost"}
    return out


VENDOR_TTL = 7 * 86400


def blizzard_vendor_prices(api: BlizzardApi, item_ids: set[int], cache_file: Path, now: float) -> dict[int, int]:
    """Vendor sell prices from Blizzard's Forever item data (no Classic fallback), cached for a week."""
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    missing = [i for i in item_ids if now - cache.get(str(i), {}).get("at", 0) > VENDOR_TTL]

    def fetch(item_id: int):
        try:
            return item_id, api.get(f"/data/wow/item/{item_id}", "static").get("sell_price")
        except ApiError:
            return item_id, None

    if missing:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for item_id, price in pool.map(fetch, missing):
                cache[str(item_id)] = {"sell": price, "at": now}
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache))
    return {i: cache[str(i)]["sell"] for i in item_ids if cache.get(str(i), {}).get("sell")}


def names(api: BlizzardApi, item_ids: set[int]) -> dict[int, str]:
    cache = load_cache()
    missing = [i for i in item_ids if str(i) not in cache]

    def fetch(item_id: int):
        try:
            d = api.item(item_id)
            return item_id, {"name": d.get("name", f"item {item_id}"),
                             "quality": (d.get("quality") or {}).get("type", "")}
        except ApiError:
            return item_id, None

    if missing:
        unknown = set()
        with ThreadPoolExecutor(max_workers=8) as pool:
            for item_id, info in pool.map(fetch, missing):
                if info:
                    cache[str(item_id)] = info
                else:
                    unknown.add(item_id)
        if unknown:
            for item_id, info in rankedboost_names(unknown).items():
                cache[str(item_id)] = info
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(dict(sorted(cache.items(), key=lambda kv: int(kv[0]))), indent=0) + "\n")
    return {i: cache.get(str(i), {}).get("name", f"item {i}") for i in item_ids}

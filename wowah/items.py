"""Item names, cached in data/items.json so each item is looked up once."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .api import ApiError, BlizzardApi

CACHE = Path(__file__).resolve().parent.parent / "data" / "items.json"


def load_cache() -> dict[str, dict]:
    return json.loads(CACHE.read_text()) if CACHE.exists() else {}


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
        with ThreadPoolExecutor(max_workers=8) as pool:
            for item_id, info in pool.map(fetch, missing):
                if info:
                    cache[str(item_id)] = info
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(dict(sorted(cache.items(), key=lambda kv: int(kv[0]))), indent=0) + "\n")
    return {i: cache.get(str(i), {}).get("name", f"item {i}") for i in item_ids}

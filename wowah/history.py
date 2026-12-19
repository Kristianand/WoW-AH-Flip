"""Price history: hourly snapshots rolled up into one small CSV per day.

Each hourly run compares the new snapshot with the previous one. A listing that had LONG or VERY_LONG
time left and is gone an hour later (or a commodity listing whose quantity dropped) was most likely
bought. It could also have been cancelled, so sales are estimates, not exact.

Files:
  state/previous.json.gz   last snapshot (auction IDs), kept between runs, not committed
  state/today.json         running totals for the current UTC day, not committed
  data/history/<date>.csv.gz   finished days, committed
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from .market import build_books, market_value

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state"
HISTORY = ROOT / "data" / "history"

# A listing with less time left than this may simply have expired between two hourly snapshots.
SALE_BUCKETS = {"LONG", "VERY_LONG"}
# Snapshots further apart than this aren't compared: too much could have expired in between.
MAX_GAP = timedelta(hours=3)

FIELDS = ["key", "item_id", "snapshots", "avg_min", "avg_market", "avg_listed", "sold_units", "sold_avg_price"]


def sales_between(previous: list[dict], current: list[dict]) -> dict[str, list[tuple[int, int]]]:
    """Units that most likely sold between two snapshots, as {key: [(unit_price, units), ...]}."""
    now = {a["id"]: a["quantity"] for a in current}
    sold: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for a in previous:
        if a.get("time_left") not in SALE_BUCKETS:
            continue
        gone = a["quantity"] - now.get(a["id"], 0)
        if gone > 0:
            sold[a["key"]].append((a["unit_price"], gone))
    return sold


class Day:
    """Running totals for one UTC day."""

    def __init__(self, day: str, snapshots: int = 0, items: dict | None = None):
        self.day = day
        self.snapshots = snapshots
        # key -> [item_id, snapshots_listed, sum_min, sum_market, sum_quantity, sold_units, sold_value]
        self.items: dict[str, list[int]] = items or {}

    def add_snapshot(self, listings: list[dict], sold: dict[str, list[tuple[int, int]]]) -> None:
        self.snapshots += 1
        for key, book in build_books(listings).items():
            row = self._row(key, book.item_id)
            row[1] += 1
            row[2] += book.floor
            row[3] += market_value(book.levels)
            row[4] += book.quantity
        ids = {a["key"]: a["item_id"] for a in listings}
        for key, sales in sold.items():
            row = self._row(key, ids.get(key) or int(key.split(":")[0]))
            row[5] += sum(q for _, q in sales)
            row[6] += sum(p * q for p, q in sales)

    def _row(self, key: str, item_id: int) -> list[int]:
        return self.items.setdefault(key, [item_id, 0, 0, 0, 0, 0, 0])

    def rows(self) -> list[dict]:
        out = []
        for key, (item_id, seen, s_min, s_market, s_qty, sold, sold_value) in sorted(self.items.items()):
            out.append({
                "key": key,
                "item_id": item_id,
                "snapshots": seen,
                "avg_min": s_min // seen if seen else "",
                "avg_market": s_market // seen if seen else "",
                "avg_listed": round(s_qty / self.snapshots, 1) if self.snapshots else 0,
                "sold_units": sold,
                "sold_avg_price": sold_value // sold if sold else "",
            })
        return out

    def write_csv(self, folder: Path = HISTORY) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{self.day}.csv.gz"
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(self.rows())
        # mtime=0 keeps the file byte-identical when nothing changed.
        with open(path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as fh:
            fh.write(buf.getvalue().encode())
        return path

    def to_json(self) -> dict:
        return {"day": self.day, "snapshots": self.snapshots, "items": self.items}

    @classmethod
    def from_json(cls, d: dict) -> "Day":
        return cls(d["day"], d["snapshots"], d["items"])


def collect(listings: list[dict], updated: datetime, state: Path = STATE, history: Path = HISTORY) -> str:
    """Add one snapshot to the history. Returns a short description of what happened."""
    state.mkdir(parents=True, exist_ok=True)
    prev_path, day_path = state / "previous.json.gz", state / "today.json"

    previous = None
    if prev_path.exists():
        with gzip.open(prev_path, "rt") as fh:
            previous = json.load(fh)
        if previous["updated"] == updated.isoformat():
            return f"no new data since {updated:%Y-%m-%d %H:%M} UTC"

    notes = []
    today = updated.date().isoformat()
    day = Day.from_json(json.loads(day_path.read_text())) if day_path.exists() else Day(today)
    if day.day != today:
        notes.append(f"finished {day.day}: {day.write_csv(history).name}")
        day = Day(today)

    sold = {}
    if previous and updated - datetime.fromisoformat(previous["updated"]) <= MAX_GAP:
        sold = sales_between(previous["listings"], listings)
    day.add_snapshot(listings, sold)
    notes.append(f"{today}: snapshot {day.snapshots}, {sum(q for s in sold.values() for _, q in s)} units likely sold")

    day_path.write_text(json.dumps(day.to_json(), separators=(",", ":")))
    keep = ("id", "key", "item_id", "unit_price", "quantity", "time_left")
    with gzip.open(prev_path, "wt") as fh:
        json.dump({"updated": updated.isoformat(),
                   "listings": [{k: a[k] for k in keep} for a in listings]}, fh, separators=(",", ":"))
    return "; ".join(notes)


def load(days: int = 14, history: Path = HISTORY, until: date | None = None) -> dict[str, dict]:
    """Summarise the last `days` finished days per item key.

    Returns {key: {"sold_per_day", "price", "days"}}, where price is the median daily average sale price
    (or the median daily market value when nothing sold).
    """
    files = sorted(history.glob("*.csv.gz"))
    if until:
        files = [f for f in files if f.name[:10] <= until.isoformat()]
    files = files[-days:]
    if not files:
        return {}
    per_key: dict[str, list[dict]] = defaultdict(list)
    for f in files:
        with gzip.open(f, "rt") as fh:
            for row in csv.DictReader(fh):
                per_key[row["key"]].append(row)
    out = {}
    for key, rows in per_key.items():
        sold = sum(int(r["sold_units"]) for r in rows)
        sale_prices = [int(r["sold_avg_price"]) for r in rows if r["sold_avg_price"]]
        markets = [int(r["avg_market"]) for r in rows if r["avg_market"]]
        price = statistics.median(sale_prices) if sale_prices else (statistics.median(markets) if markets else None)
        out[key] = {"sold_per_day": sold / len(files), "price": int(price) if price else None, "days": len(files)}
    return out

"""Cheapest 1-300 route for each crafting profession at the latest Horde AH prices.

data/professions.json (tools/build_professions_ref.py) holds every recipe's skill levels, reagents and source.
A craft gives a point for sure until the recipe turns yellow; from there the chance falls evenly to zero at grey.
The plan picks one recipe for every skill point so that the whole route costs least, counting:
  - materials at what the needed quantity really costs on the AH right now (walking up the listings), or from a
    vendor, or made yourself where that is cheaper;
  - each trainer fee, recipe and tool, once;
  - things made on the way that a later step uses, so nothing is bought twice.
Two routes are worked out: "outlay" (spend the least) and "net" (least after selling what is left to a vendor).
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from pathlib import Path

REF = Path(__file__).resolve().parent.parent / "data" / "professions.json"
TOP = 300
CRAFT_COST = 100     # copper: what a craft's few seconds are worth, so the route avoids nearly grey recipes
SWITCH_COST = 1000   # copper: don't change recipe to save less than this
INF = float("inf")


class Market:
    """What a quantity of an item costs: vendor price, or the AH listings from the cheapest up."""

    def __init__(self, vendor: dict[int, int], levels: dict[int, list[tuple[int, int]]], usual: dict[int, float]):
        self.vendor, self.levels, self.usual = vendor, levels, usual

    def listed(self, item: int) -> int:
        return sum(q for _, q in self.levels.get(item, ()))

    def total(self, item: int, qty: float) -> float:
        if qty <= 0:
            return 0.0
        if item in self.vendor:
            return self.vendor[item] * qty
        levels = self.levels.get(item)
        if not levels:
            return INF
        cost, left = 0.0, qty
        for price, q in levels:
            take = min(q, left)
            cost += take * price
            left -= take
            if left <= 0:
                return cost
        # Not enough listed: the rest has to be waited for, so count it dear.
        return cost + left * 2 * max(levels[-1][0], self.usual.get(item, 0))

    def unit(self, item: int, qty: float) -> float:
        return self.total(item, max(qty, 1)) / max(qty, 1)


def chance(t: list[int], skill: int) -> float:
    if skill < t[1]:
        return 1.0
    return max(0.0, (t[3] - skill) / (t[3] - t[1])) if t[3] > t[1] else 0.0


class Planner:
    def __init__(self, recipes: list[dict], market: Market, sell: dict[int, int], net: bool):
        self.m, self.sell, self.net = market, sell, net
        self.rec, self.fee = [], []
        for r in recipes:
            fee = self._price_of_recipe(r)
            if fee is not None:
                self.rec.append(r)
                self.fee.append(fee)
        self.maker = {}
        for k, r in enumerate(self.rec):    # materials you can make: only from recipes a trainer teaches
            if r["o"] and r["src"] != "scroll" and (r["o"] not in self.maker or r["learn"] < self.rec[self.maker[r["o"]]]["learn"]):
                self.maker[r["o"]] = k
        self.qty: dict[int, float] = {}

    def _price_of_recipe(self, r: dict) -> float | None:
        if r["src"] != "scroll":
            return r.get("fee", 0)
        ah = self.m.levels.get(r["scroll"])
        ah = ah[0][0] if ah else None
        ven = r.get("vendor")
        if ven and (ah is None or (not r.get("limited") and ven <= ah)):
            return ven
        return ah

    # --- cost of one unit -------------------------------------------------------------------------------
    def buy_unit(self, i: int) -> float:
        return self.m.unit(i, self.qty.get(i, 20))

    def unit(self, i: int, skill: int, seen: tuple = ()) -> float:
        key = (i, skill)
        if not seen and key in self._u:
            return self._u[key]
        best = self.buy_unit(i)
        k = self.maker.get(i)
        if k is not None and self.rec[k]["learn"] <= skill and i not in seen:
            r = self.rec[k]
            best = min(best, sum(q * self.unit(x, skill, (*seen, i)) for x, q in r["r"]) / r["q"])
        if not seen:
            self._u[key] = best
        return best

    def makes(self, i: int, skill: int) -> bool:
        return self.maker.get(i) is not None and self.unit(i, skill) < self.buy_unit(i) * 0.999

    # --- one pass over the skill points -----------------------------------------------------------------
    def route(self, later: dict[int, list[float]], owned: set[int], banned: set[int]) -> list[int] | None:
        """later[item][skill] = units of it that steps after that skill use."""
        self._u = {}
        n = len(self.rec)
        best_any, back = 0.0, [[0] * n for _ in range(TOP)]
        cost, used = [INF] * n, [0.0] * n
        prev_best = 0
        active = [k for k in range(n) if k not in banned]
        knots = sorted({r["learn"] for r in self.rec})   # unit costs only change when a recipe is learned
        knot_of, j = [1] * (TOP + 1), 0
        for s in range(1, TOP + 1):
            while j + 1 < len(knots) and knots[j + 1] <= s:
                j += 1
            knot_of[s] = knots[j]
        fixed = [0 if k in owned else self.fee[k] for k in range(n)]
        for s in range(1, TOP):
            b, bk, row = INF, -1, back[s]
            for k in active:
                r = self.rec[k]
                if r["learn"] > s or r["t"][3] <= s:
                    cost[k] = INF
                    continue
                stay, move = cost[k], best_any + fixed[k] + SWITCH_COST
                if stay <= move:
                    c, u, row[k] = stay, used[k], k
                else:
                    c, u, row[k] = move, 0.0, prev_best
                crafts = 1 / chance(r["t"], s)
                mats = self._mats(k, knot_of[s])
                if mats == INF:
                    cost[k] = INF
                    continue
                made = crafts * r["q"]
                back_value = 0.0
                if r["o"]:
                    want = later.get(r["o"])
                    useful = min(made, max(0.0, want[s] - u)) if want else 0.0
                    if useful:
                        back_value = useful * self.unit(r["o"], knot_of[s])
                    if self.net:
                        back_value += (made - useful) * self.sell.get(r["o"], 0)
                c += max(mats * crafts - back_value, 0.0) + CRAFT_COST * crafts
                cost[k], used[k] = c, u + made
                if c < b:
                    b, bk = c, k
            if bk < 0:
                return None
            best_any, prev_best = b, bk
        out, k = [0] * TOP, prev_best
        for s in range(TOP - 1, 0, -1):
            out[s] = k
            k = back[s][k]
        return out[1:]

    def _mats(self, k: int, skill: int) -> float:
        key = (-1 - k, skill)
        if key not in self._u:
            self._u[key] = sum(q * self.unit(x, skill) for x, q in self.rec[k]["r"])
        return self._u[key]

    # --- what a route really costs ----------------------------------------------------------------------
    def evaluate(self, points: list[int]) -> dict:
        self._u = {}
        steps = []
        for s, k in enumerate(points, 1):
            if steps and steps[-1]["k"] == k:
                steps[-1]["b"] = s + 1
            else:
                steps.append({"k": k, "a": s, "b": s + 1})
        stock, buy = defaultdict(float), defaultdict(float)
        need_at: dict[int, list[tuple[int, float]]] = defaultdict(list)
        unlocked, tools = set(), {}

        def take(i, q, skill, depth=0):
            need_at[i].append((skill, q))
            got = min(stock[i], q)
            stock[i] -= got
            q -= got
            if q <= 1e-9:
                return
            if depth < 6 and self.makes(i, skill):
                k = self.maker[i]
                unlocked.add(k)
                r = self.rec[k]
                times = math.ceil(q / r["q"] - 1e-9)
                for x, n in r["r"]:
                    take(x, n * times, skill, depth + 1)
                stock[i] += times * r["q"] - q
            else:
                buy[i] += q

        crafts_total = 0
        for st in steps:
            r = self.rec[st["k"]]
            unlocked.add(st["k"])
            for group in r.get("tools", []):
                if not any(x in tools or stock[x] >= 1 for x in group):
                    x = min(group, key=lambda g: self.unit(g, st["a"]))
                    if self.unit(x, st["a"]) < INF:
                        tools[x] = st["a"]
                        take(x, 1, st["a"])
            st["n"] = math.ceil(sum(1 / chance(r["t"], s) for s in range(st["a"], st["b"])) - 1e-9)
            crafts_total += st["n"]
            for x, q in r["r"]:
                take(x, q * st["n"], st["a"])
            if r["o"]:
                stock[r["o"]] += st["n"] * r["q"]
        materials = sum(self.m.total(i, q) for i, q in buy.items())
        fees = sum(self.fee[k] for k in unlocked)
        sold = sum(math.floor(q + 1e-9) * self.sell.get(i, 0) for i, q in stock.items() if i not in tools)
        total = materials + fees
        later = {}
        for i, uses in need_at.items():
            arr = [0.0] * (TOP + 1)
            for s, q in uses:
                for x in range(1, s):
                    arr[x] += q
            later[i] = arr
        return {"steps": steps, "buy": dict(buy), "unlocked": unlocked, "tools": tools, "later": later,
                "materials": materials, "fees": fees, "sold": sold, "total": total,
                "score": total - (sold if self.net else 0) + CRAFT_COST * crafts_total + SWITCH_COST * len(steps)}

    def solve(self) -> dict | None:
        best, later, owned, banned = None, {}, set(), set()

        def refine(rounds, banned):
            nonlocal later, owned
            top = None
            for _ in range(rounds):
                pts = self.route(later, owned, banned)
                if pts is None:
                    break
                ev = self.evaluate(pts)
                ev["points"] = pts
                self.qty = {i: max(q, 1) for i, q in ev["buy"].items()} | {
                    i: q for i, q in self.qty.items() if i not in ev["buy"]}
                if top and ev["points"] == top["points"]:
                    break
                later, owned = ev["later"], ev["unlocked"]
                if top is None or ev["score"] < top["score"]:
                    top = ev
            return top

        best = refine(8, banned)
        if best is None:
            return None
        for _ in range(3):           # would the route be cheaper without one of the recipes that cost money?
            better = False
            for k in sorted(best["unlocked"], key=lambda k: -self.fee[k])[:8]:
                if self.fee[k] < 300:
                    break
                later, owned = best["later"], best["unlocked"] - {k}
                trial = refine(2, banned | {k})
                if trial and trial["score"] < best["score"] - 1:
                    best, better = trial, True
                    banned = banned | {k}
                    break
            if not better:
                break
        self._u = {}
        return best


def _card(pl: Planner, ev: dict, names: dict[int, str]) -> dict:
    """The route as the dashboard needs it: it recounts crafts and the shopping list from any starting skill."""
    steps, makers, items = [], {}, {}

    def note(i, skill):
        if i in items:
            return
        q = ev["buy"].get(i, 0)
        vendor = i in pl.m.vendor
        items[i] = {"n": names.get(i, f"item {i}"), "c": None, "v": vendor}
        u = pl.m.unit(i, q or 20)
        if u < INF:
            items[i]["c"] = round(u, 2)
        if not vendor:
            items[i]["listed"] = pl.m.listed(i)
            if pl.m.usual.get(i):
                items[i]["usual"] = round(pl.m.usual[i], 1)
        if pl.sell.get(i):
            items[i]["sell"] = pl.sell[i]
        if pl.makes(i, TOP):
            k = pl.maker[i]
            r = pl.rec[k]
            makers[i] = {"r": r["r"], "q": r["q"], "learn": r["learn"], "n": r["n"], "fee": pl.fee[k], "id": r["id"]}
            for x, _ in r["r"]:
                note(x, skill)

    for st in ev["steps"]:
        r, k = pl.rec[st["k"]], st["k"]
        for x, _ in r["r"]:
            note(x, st["a"])
        if r["o"]:
            note(r["o"], st["a"])
        row = {"a": st["a"], "b": st["b"], "id": r["id"], "n": r["n"], "o": r["o"], "q": r["q"], "r": r["r"], "t": r["t"],
               "src": r["src"], "learn": r["learn"], "fee": pl.fee[k]}
        if r.get("fee_est"):
            row["fee_est"] = True
        if r["src"] == "scroll":
            row["scroll"] = r["scroll"]
            row["from"] = "vendor" if pl.fee[k] == r.get("vendor") else "ah"
            row["limited"] = bool(r.get("limited"))
        need = [x for x, a in ev["tools"].items() if a == st["a"]]    # listed where it is first needed
        if need:
            row["tools"] = need
            for x in need:
                note(x, st["a"])
        steps.append(row)
    return {"total": round(ev["total"]), "materials": round(ev["materials"]), "fees": round(ev["fees"]),
            "sold": round(ev["sold"]), "steps": steps, "makers": makers, "items": items}


def market_from(conn: sqlite3.Connection, vendor: dict[int, int], ids: set[int],
                books: dict | None = None) -> Market:
    """Live listings if this run has them, else the newest hour stored in the database (lowest price only)."""
    usual = {}
    for i, v in conn.execute("SELECT item_id, SUM(sum_min) * 1.0 / SUM(snapshots) FROM daily WHERE key = item_id "
                             "AND snapshots > 0 AND day >= (SELECT date(MAX(day), '-3 day') FROM daily) GROUP BY item_id"):
        usual[i] = v
    if books is not None:
        levels = {i: books[str(i)].levels for i in ids if str(i) in books}
    else:
        levels = {i: [(round(p), n)] for i, p, n in conn.execute(
            "SELECT item_id, sum_min * 1.0 / snapshots, sum_listed / snapshots FROM daily WHERE key = item_id "
            "AND snapshots > 0 AND day = (SELECT MAX(day) FROM daily)") if i in ids and n}
    return Market(vendor, levels, usual)


def guide_rows(conn: sqlite3.Connection, books: dict | None = None, ref: Path = REF) -> list[dict]:
    if not ref.exists():
        return []
    d = json.loads(ref.read_text())
    names = {5956: "Blacksmith Hammer"} | dict(conn.execute("SELECT item_id, name FROM items WHERE name IS NOT NULL"))
    names |= {int(k): v for k, v in d["names"].items()}
    sell = {int(k): v for k, v in d["sell"].items()}
    vendor = {int(k): v for k, v in d["vendor"].items()}
    ids = {x for r in d["recipes"] for x, _ in r["r"]} | {r["o"] for r in d["recipes"] if r["o"]} | {
        r["scroll"] for r in d["recipes"] if r["src"] == "scroll"} | {
        x for r in d["recipes"] for g in r.get("tools", []) for x in g}
    market = market_from(conn, vendor, ids, books)
    rows = []
    for prof, info in d["professions"].items():
        recipes = [r for r in d["recipes"] if r["p"] == prof and r["learn"] < TOP]
        row = {"prof": prof, "ranks": info["ranks"], "routes": {}}
        plans = {mode: Planner(recipes, market, sell, mode == "net") for mode in ("outlay", "net")}
        found = [ev["points"] for ev in (pl.solve() for pl in plans.values()) if ev]
        for mode, pl in plans.items():    # a route found for one goal is sometimes the better one for the other
            if found:
                points = min(found, key=lambda p: pl.evaluate(p)["score"])
                pl.qty.update(pl.evaluate(points)["buy"])
                row["routes"][mode] = _card(pl, pl.evaluate(points), names)
        if row["routes"]:
            rows.append(row)
    return rows

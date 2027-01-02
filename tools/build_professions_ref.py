"""Build data/professions.json: every recipe of the six crafting professions in WoW: Forever, with its skill
levels (orange, yellow, green, grey), reagents and where a Horde player learns it. Run by hand after a patch.

    python3 -I tools/build_professions_ref.py <skillup-forever checkout> <folder with trainer pages> <tk.gg recipes.json> data/professions.json

Sources
- SkillUp Forever by cjber (https://github.com/cjber/skillup-forever, GPL-3.0-or-later): skill levels, reagents,
  recipe items, vendor and sell prices, all from the game's own tables (build 1.60.1) via wago.tools; Classic
  trainer fees from CMaNGOS classic-db (GPL-3.0); vendor items from LibPeriodicTable-3.1 (LGPL-2.1).
- RankedBoost's Forever trainer pages (<prof>-trainers/ saved as rbt_<prof>.html): which recipes trainers teach
  in Forever, at what skill and price, and where the Horde trainers stand.
- auctionhouse.tk.gg/api/recipes: item names.
"""
import html
import json
import re
import sys
from pathlib import Path

PROFS = {171: "Alchemy", 164: "Blacksmithing", 333: "Enchanting", 202: "Engineering", 165: "Leatherworking",
         197: "Tailoring"}
# Corrections seen in game. Sandpaper: listed at 120, but not learnable before 125 (player report, 1 Jan 2027).
LEARN_SKILL = {("Engineering", "Sandpaper"): 125}
# Taught by no Forever trainer because every beginner already knows them.
KNOWN = {"Brown Linen Shirt", "Simple Linen Pants", "Enchant Bracer - Minor Deflect"}
# Not on RankedBoost's trainer page, but taught in Classic and used by both published Forever routes.
CLASSIC_TRAINER = {"Nightscape Pants"}
# Horde (or neutral) trainers for each rank, from RankedBoost's trainer pages (2 Jan 2027).
TRAINERS = {
    "Alchemy": ["Yelmak, The Drag, Orgrimmar", "Doctor Herbert Halsey, The Apothecarium, Undercity",
                "Rogvar, Stonard, Swamp of Sorrows"],
    "Blacksmithing": ["Snarl, Valley of Honor, Orgrimmar", "Saru Steelfury, Valley of Honor, Orgrimmar",
                      "Brikk Keencraft, Booty Bay, Stranglethorn Vale"],
    "Enchanting": ["Godan, The Drag, Orgrimmar", "Hgarth, Sun Rock Retreat, Stonetalon Mountains",
                   "Annora, inside Uldaman, Badlands (elites guard her: bring a group and your materials)"],
    "Engineering": ["Nogg, Valley of Honor, Orgrimmar", "Roxxik, Valley of Honor, Orgrimmar",
                    "Buzzek Bracketswing, Gadgetzan, Tanaris"],
    "Leatherworking": ["Karolek, The Drag, Orgrimmar", "Una, Thunder Bluff",
                       "Hahrana Ironhide, Camp Mojache, Feralas"],
    "Tailoring": ["Magar, The Drag, Orgrimmar", "Josef Gregorian, The Magic Quarter, Undercity",
                  "Daryl Stack, Tarren Mill, Hillsbrad Foothills"],
}
NUM = r"-?\d+(?:\.\d+)?"


def block(text: str, name: str) -> str:
    i = text.index(f"ns.{name} = {{")
    return text[i:text.index("\n}", i)]


def pairs(text: str, name: str) -> dict[int, float]:
    return {int(a): float(b) for a, b in re.findall(rf"\[(\d+)\] = ({NUM}),", block(text, name))}


def lists(text: str, name: str) -> dict[int, list[float]]:
    return {int(a): [float(x) for x in re.findall(NUM, b)]
            for a, b in re.findall(r"\[(\d+)\] = \{([^{}]*)\}", block(text, name))}


def copper(s: str) -> int:
    return sum(int(n) * {"g": 10000, "s": 100, "c": 1}[u] for n, u in re.findall(r"(\d+) ?([gsc])\b", s))


def strip(t: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<(style|script).*?</\1>", "", t))))


def trainer_page(path: Path) -> dict[str, tuple[int, int]]:
    rec = {}
    for n, sk, fee in re.findall(r'class="ptr-rec__n">([^<]+)</span><span class="ptr-rec__k">.*?<b>(\d+)</b>(?:<i>(.*?)</i>)?',
                                 path.read_text(), re.S):
        rec.setdefault(html.unescape(n), (int(sk), copper(strip(fee))))
    return rec


def main(src: Path, pages: Path, itemnames: Path, out: Path) -> None:
    R, T, V, TR, S, TO = ((src / "Data" / f"{n}.lua").read_text()
                          for n in ("Recipes", "Thresholds", "Vendor", "Trainer", "Sources", "Tools"))
    th = lists(T, "Thresholds")
    scroll, need_spell = lists(R, "RecipeScrolls"), pairs(R, "ScrollAbilities")
    sell, vend, fees = pairs(R, "ItemSellPrices"), pairs(V, "VendorPrices"), lists(TR, "TrainerFees")
    side = dict((int(a), b) for a, b in re.findall(r'\[(\d+)\] = "([AH]?)"', block(V, "VendorPatternSides")))
    limited = {int(x) for x in re.findall(r"^\t\[(\d+)\] = \{", block(S, "LimitedStock"), re.M)}
    event = {int(x) for x in re.findall(r"\[(\d+)\]", block(V, "EventVendors"))} if "ns.EventVendors" in V else set()
    ranks = {int(a): [[int(float(x)) for x in re.findall(NUM, r)] for r in re.findall(r"\{([^{}]+)\}", b)]
             for a, b in re.findall(r"\[(\d+)\] = \{ (.*) \},", block(TR, "TrainerRanks"))}
    tools = {int(a): [[int(x) for x in re.findall(r"\d+", g)] for g in re.findall(r"\{([^{}]+)\}", b)]
             for a, b in re.findall(r"\[(\d+)\] = \{ (.*?) \}, --", block(TO, "RecipeTools"))}
    names = {int(i): n for n, i in re.findall(r'\["((?:[^"\\]|\\.)+)"\] = (\d+),', block(R, "RecipeNames"))}
    for i, n in re.findall(r"\[(\d+)\] = \{[^\n]*\}, -- ([^\n]+)", T):
        names.setdefault(int(i), n)

    out_profs, recipes, used = {}, [], set()
    for line, prof in PROFS.items():
        taught = trainer_page(pages / f"rbt_{prof.lower()}.html")
        seen, classic = set(), []
        for m in re.finditer(rf"\[(\d+)\] = \{{ skillLine = {line}, reagents = \{{(.*?)\}} \}}, output = (false|\{{[^}}]*\}})([^\n]*)", R):
            i = int(m.group(1))
            if i not in th or "cooldown" in m.group(4):
                continue
            reag = [[int(a), int(b)] for a, b in re.findall(r"itemID = (\d+), quantity = (\d+)", m.group(2) + "}")]
            o = re.search(rf"itemID = (\d+), quantity = ({NUM})", m.group(3))
            n, t = names.get(i, f"recipe {i}"), [int(x) for x in th[i]]
            page = n.removeprefix("Enchant ")      # the Enchanting page leaves "Enchant" out
            r = {"id": i, "n": n, "p": prof, "o": int(o.group(1)) if o else None, "q": float(o.group(2)) if o else 1,
                 "r": reag, "t": t}
            if tools.get(i):
                r["tools"] = tools[i]
            sc = scroll.get(i)
            if sc:
                item, skill = int(sc[0]), int(sc[1])
                if item in need_spell:
                    continue                       # needs a specialisation
                r.update(src="scroll", scroll=item, learn=skill)
                if vend.get(item) and side.get(item) in ("", "H") and item not in event:
                    r.update(vendor=int(vend[item]), limited=item in limited)
            elif page in taught:
                seen.add(page)
                fee = taught[page][1]
                if not fee:                        # the page gives no price: most need a specialisation
                    if prof != "Enchanting":
                        continue
                    fee, r["fee_est"] = int(fees[i][0]) if i in fees else 5000, True
                r.update(src="trainer", learn=LEARN_SKILL.get((prof, n), taught[page][0]), fee=fee)
            elif n in KNOWN:
                r.update(src="known", learn=1)
            elif n in CLASSIC_TRAINER and i in fees:
                r.update(src="trainer", learn=int(fees[i][1]), fee=int(fees[i][0]), fee_est=True)
            elif i in fees:
                classic.append(n)                  # taught in Classic, but on no Forever trainer list
                continue
            elif t[0] == 1 and t[1] <= 60:
                r.update(src="known", learn=1)     # known from the start
            else:
                continue                           # nobody is known to teach it
            r["learn"] = max(1, r["learn"])
            recipes.append(r)
            used |= {x for x, _ in reag} | ({r["o"]} if r["o"] else set()) | {x for g in r.get("tools", []) for x in g}
            used |= {r["scroll"]} if sc else set()
        print(prof, sum(r["p"] == prof for r in recipes), "recipes; taught but not matched:", sorted(set(taught) - seen)[:12])
        print("   Classic trainer only, left out:", classic)
        print("   known from the start:", [(r["n"], r["t"]) for r in recipes if r["p"] == prof and r["src"] == "known"])
        out_profs[prof] = {"ranks": [[*r, w] for r, w in zip(ranks[line], TRAINERS[prof])]}
        print("   ", out_profs[prof])
    inames = {int(k): v["name"] for k, v in json.loads(itemnames.read_text())["items"].items()}
    for r in recipes:
        if r["o"]:
            inames.setdefault(r["o"], r["n"])
    data = {"names": {str(i): inames[i] for i in sorted(used) if i in inames}, "about": "Built by tools/build_professions_ref.py, which lists the sources. Contains data from SkillUp "
                     "Forever (GPL-3.0-or-later), so this file is under GPL-3.0-or-later.",
            "professions": out_profs, "recipes": recipes,
            "vendor": {str(i): vend[i] for i in sorted(used) if i in vend and i not in limited},
            "sell": {str(i): int(sell[i]) for i in sorted(used) if sell.get(i)}}
    out.write_text(json.dumps(data, separators=(",", ":")))
    print(len(recipes), "recipes,", out.stat().st_size, "bytes")


if __name__ == "__main__":
    main(*(Path(a) for a in sys.argv[1:5]))

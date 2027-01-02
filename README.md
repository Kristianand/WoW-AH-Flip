# WoW-AH-Flip

Finds auction house flips on **WoW: Forever, EU PvP** from Blizzard's official Game Data API.

The data refreshes about once an hour. One scan downloads your Horde AH (~360k listings) and takes about 10 seconds.

## What it finds

- **Snipes**: listings well below an item's usual price. You buy them and relist just under the next-cheapest listing in the same AH.
- **Cross-AH** (off by default, `--neutral 116`): items cheaper in one AH than you can list them for in the other (Horde AH <-> Blackwater).

Profit is shown after the 5% AH cut (`--cut`) and **before deposits**. Everything is based on **asking prices, not sales**: the API doesn't show what sold, so a high price on a thin AH can be a price nobody pays. Check that an item actually sells before buying in bulk.

## Setup

1. Create an API client at <https://community.developer.battle.net/access/clients> (any name, no redirect URL needed).
2. Python 3.10+, no packages to install.
3. Set the client's ID and secret:

```bash
export BLIZZARD_CLIENT_ID=your-client-id
export BLIZZARD_CLIENT_SECRET=your-client-secret
```

## Run

```bash
python -m wowah scan --out reports/latest.md
```

Useful options (`python -m wowah scan --help` lists them all):

| Option | Default | Meaning |
|---|---|---|
| `--house` | 113 | your faction AH |
| `--neutral` | off | also scan this Blackwater AH (116) |
| `--min-profit` | 1 | minimum profit per flip, in gold |
| `--min-margin` | 0.10 | minimum profit per unit, as a share of its cost |
| `--top` | 25 | rows per table |
| `--max-roi` | 3 | drop flips above 300% return unless at least `--deep-supply` (20) units stay listed |
| `--save` | off | keep the raw snapshot in `data/snapshots/` |
| `--min-sold` | 1 | with history: skip items selling fewer units per day |
| `--max-days` | 3 | with history: buy at most this many days' worth of sales |

## Price database

The **Collect prices** workflow (`.github/workflows/collect.yml`) runs every hour on GitHub Actions (Blizzard publishes once an hour, at a minute that moves). Three things start it: an outside scheduler (cron-job.org) at :17, GitHub's own schedule at :07 (which GitHub often drops), and a claude.ai task that starts a run if the newest stored data is more than 90 minutes old. A run stores the newest snapshot Blizzard has and never waits for the next one, because waiting uses up Actions minutes; each snapshot stays up until the next, so none is lost. A run that finds it already stored uploads nothing. Any hour that is still missed is filled later from auctionhouse.tk.gg's 24-hour figures (lowest price and units sold per item), marked as such on the dashboard. It downloads the Horde AH and compares it with the previous hour. A listing that shrank was bought. One that disappeared with LONG or VERY_LONG time left counts as **likely sold** only if it was priced at or below the cheapest listing of that item still up (and at most 3x its usual sale price); pricier ones that vanish were most likely cancelled. Sales are still estimates.

### Your Auctionator scans

On the dashboard, pick `WTF/Account/<account>/SavedVariables/Auctionator.lua` after an Auctionator Full Scan and `/reload`. The page re-judges each flip against the lowest price in that scan (Buy / Skip) and saves the scan to the dashboard's own data. The scheduled dashboard refresh copies new scans into `data/auctionator/`, and the next hourly run imports them into the `auctionator_scans` and `auctionator` tables (lowest price per item per scan).

### Second sources

Each run also reads two free sites built on the same Blizzard snapshots (no key; at most one request per house per hour, as they ask):

- [auctionhouse.tk.gg](https://auctionhouse.tk.gg/data/): its last-24-hour sales per item fill in Sold/day and usual price for plain items until our own history covers 3 days.
- [Umbral Market](https://umbralmarket.com/forever/developers): TSM's region sale rate, shown next to each flip. Its terms require a visible "Data by Umbral Market" link wherever the data is shown.

Item categories come from both: Umbral gives Blizzard's numeric class and subclass IDs (plus slot, quality and levels), tk.gg the names. Items both list build the ID-to-name table (`item_classes`; majority wins where they disagree), which then names every item in `item_info`, including those tk.gg has as "Unknown". Flips and best sellers are exported with their class and subclass.

Every run checks both against Blizzard's data (same lowest price and quantity per item) and stores the result in the `checks` table. If either site is down the run carries on without it.

Everything goes into an SQLite database, `wowah.db.gz`, kept as an asset of the repo's **database** release, not in git:

| Table | What |
|---|---|
| `snapshots` | one row per hour: listings, units, estimated sales |
| `daily` | per item and day: average floor and market price, units listed, units sold, sale value |
| `hourly` | per item that sold in that hour (last 3 days) |
| `flips` | each hour's top 50 flips (last 14 days) |
| `items` | item names |
| `staple_hours` | per hour, for the ~250 best-selling staples: lowest price, units listed and sold (last 4 months), for the strategies |
| `gap_hours`, `gap_items` | hours no run collected, filled from tk.gg (last 4 months) |
| `vendor_flips` | listings below what a vendor pays (last 14 days) |

**Strategies** (`wowah/strategies.py`, the dashboard's Strategies tab): from `staple_hours` and `daily`, the cheapest and dearest hour of the day per staple (from 2 full days of data, reliable from 7), the cheapest and dearest weekday (from 14 days, reliable from 28) and staples with under half a day of sales listed.

**Profession guides** (`wowah/guides.py`, the dashboard's Profession guides tab): the cheapest 1-300 route for Alchemy, Blacksmithing, Enchanting, Engineering, Leatherworking and Tailoring, worked out every hour from the live listings. `data/professions.json` holds every recipe's skill levels, reagents and source; `tools/build_professions_ref.py` builds it and lists where it comes from. That file contains data from [SkillUp Forever](https://github.com/cjber/skillup-forever) by cjber and is under GPL-3.0-or-later.

**Vendor prices** come only from Blizzard's WoW Forever item data (`static-forever-eu`) or from prices checked in game (`wowah/vendor.py`). auctionhouse.tk.gg's vendor prices are Classic values and are wrong for some Forever items. The **Check vendor prices** workflow (run by hand) compares all of them and uploads `vendor_prices.json` to the database release.

Days and report times are in Central European Time (set `WOWAH_TZ` to change). Each run also uploads the dashboard files (`dashboard.zip`) to the same release.

To use the history locally:

```bash
gh release download database -p wowah.db.gz -D data --clobber && gunzip -f data/wowah.db.gz
```

`scan` then uses the last 14 days automatically. It:
- skips items that sold fewer than 1 unit/day (`--min-sold`),
- prices the relist at the usual sale price (capped just under the next listing),
- buys at most 3 days' worth of sales (`--max-days`),
- adds **Sold/day** and **Usual price** columns.

`--no-history` ignores it.

**One-time setup:** in the repo's GitHub settings, under *Secrets and variables > Actions*, add `BLIZZARD_CLIENT_ID` and `BLIZZARD_CLIENT_SECRET`. Each run takes about a minute of Actions time, roughly 750 minutes a month.

## Auction house IDs (EU)

Every EU ruleset (PvP 1, Normal 2, Roleplay 3, Roleplay PvP 15) lists the same 15 auction houses, and the API doesn't say which ruleset each belongs to.

| ID | AH | Status |
|---|---|---|
| 113 | Horde, PvP | matched against in-game prices (Runecloth, Copper Ore, Soul Dust) on 2026-12-19 |
| 110 | Alliance, PvP | assumed from the ID pattern |
| 116 | Blackwater, PvP | assumed from the ID pattern, **not confirmed** |

The other houses (111/114/117, 119/120/121, 123/124/125) belong to other rulesets. 112/115/118 are empty.

## Files

- `wowah/api.py`: Blizzard API client (token, auction houses, items)
- `wowah/market.py`: market value and flip detection
- `wowah/items.py`: item names, cached in `data/items.json`. New Forever items that Blizzard's API has no data for are named from RankedBoost's item index.
- `wowah/db.py`: the SQLite price database
- `wowah/export.py`: dashboard files made from the database
- `wowah/timezone.py`: local time for reports and days
- `wowah/cli.py`: the `scan`, `collect` and `export` commands
- `tests/`: unit tests (`python -m unittest`)

## Gold farms

`data/farm_mobs.json` lists every hostile open-world mob in WoW Forever with its expected drops per kill. It is
built once by `tools/build_farm_ref.py` from two open databases: drop chances, coin, respawn times and items
from the [VMaNGOS](https://github.com/brotalnia/database) 1.12 world database, and which mobs exist in Forever
(levels, zone, spawn points) from [QuestieDB](https://github.com/Questie/QuestieDB)'s Forever NPC table.
Forever runs Classic Era content, so the 1.12 loot tables apply, but drop chances are the servers' best
estimates, not Blizzard's numbers.

Every hour `wowah/farms.py` values each drop at the usual Horde AH price after the 5% cut (only for items
selling at least 2 a day), or at its vendor price when that pays more or the item is soulbound. Vendor prices
are Forever ones (checked in game, or Blizzard's Forever item data from the vendor check, which also covers
every farm drop); an item with only a Classic vendor price is shown apart as unverified. The dashboard's Gold
farms tab turns this into gold per hour from your kills per hour, capped by how many of the mob spawn.

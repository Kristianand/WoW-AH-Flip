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
| `--save` | off | keep the raw snapshot in `data/snapshots/` |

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
- `wowah/items.py`: item names, cached in `data/items.json`
- `wowah/cli.py`: the `scan` command
- `tests/`: unit tests (`python -m unittest`)

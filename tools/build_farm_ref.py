"""Build data/farm_mobs.json: every hostile open-world mob in WoW Forever with its drop chances.

Sources (both open, both Classic 1.12 data; Forever runs Classic Era content):
- Drop chances, coin per kill, respawn times and items: the VMaNGOS world database dump
  (https://github.com/brotalnia/database, world_full_14_june_2021.sql, patch 1.12 rows).
- Which mobs exist in Forever, their levels, rank, zone and spawn points: QuestieDB's Forever NPC table
  (https://github.com/Questie/QuestieDB, data/Forever/foreverNpcDB.lua).

Usage: python tools/build_farm_ref.py world_full_14_june_2021.sql foreverNpcDB.lua data/farm_mobs.json
Prices are not stored here: wowah/farms.py values the drops with the latest AH and vendor prices.
"""
import ast, json, re, subprocess, sys, tempfile
from collections import defaultdict
from pathlib import Path
from statistics import median

PATCH = 10  # 1.12
WANT = {
 'creature_template': ['entry','patch','name','level_min','level_max','rank','loot_id','skinning_loot_id','gold_min','gold_max','type','health_max'],
 'creature_loot_template': ['entry','item','ChanceOrQuestChance','groupid','mincountOrRef','maxcount','condition_id','patch_min','patch_max'],
 'reference_loot_template': ['entry','item','ChanceOrQuestChance','groupid','mincountOrRef','maxcount','condition_id','patch_min','patch_max'],
 'skinning_loot_template': ['entry','item','ChanceOrQuestChance','groupid','mincountOrRef','maxcount','condition_id','patch_min','patch_max'],
 'creature': ['id','spawntimesecsmin','patch_min','patch_max'],
 'item_template': ['entry','patch','name','quality','class','subclass','sell_price','bonding'],
 'area_template': ['entry','map_id','zone_id','name'],
}


def read_dump(path):
    cols, rows, cur = {}, {t: [] for t in WANT}, None
    ins = re.compile(r"^INSERT INTO `(\w+)` \((.*)\) VALUES")
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            if line.startswith('INSERT INTO'):
                m = ins.match(line)
                cur = m.group(1) if m and m.group(1) in WANT else None
                if cur and cur not in cols:
                    cols[cur] = [c.strip(' `') for c in m.group(2).split(',')]
                continue
            if cur is None or not line.startswith('\t('):
                continue
            s = re.sub(r'(?<=[(,\s])NULL(?=[,)])', 'None', line.strip().rstrip(',;'))
            try:
                r = ast.literal_eval(s)
            except (ValueError, SyntaxError):
                continue
            rows[cur].append({k: r[cols[cur].index(k)] for k in WANT[cur]})
    return rows


def latest(rows):
    out = {}
    for r in rows:
        if r['patch'] <= PATCH and (r['entry'] not in out or r['patch'] > out[r['entry']]['patch']):
            out[r['entry']] = r
    return out


def main(dump, npc_lua, out):
    t = read_dump(dump)
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([sys.executable, '-I', str(Path(__file__).with_name('_questie_npcs.py')), npc_lua, f'{d}/n.json'], check=True)
        npcs = json.loads(Path(f'{d}/n.json').read_text())
    ct, items = latest(t['creature_template']), latest(t['item_template'])
    area = {r['entry']: r for r in t['area_template']}

    def table(name):
        d = defaultdict(list)
        for r in t[name]:
            if r['patch_min'] <= PATCH <= r['patch_max'] and not r['condition_id']:
                d[r['entry']].append(r)
        return d
    loot, ref, skin = table('creature_loot_template'), table('reference_loot_template'), table('skinning_loot_template')
    respawn = defaultdict(list)
    for r in t['creature']:
        if r['patch_min'] <= PATCH <= r['patch_max'] and r['spawntimesecsmin']:
            respawn[r['id']].append(r['spawntimesecsmin'])

    def expect(entries, mult=1.0, acc=None, depth=0):
        """Expected number of each item per kill, following mangos loot rules: ungrouped entries roll on
        their own; a group drops one item (set chances first, the rest share what is left); a negative
        count points to a shared reference table."""
        acc = defaultdict(float) if acc is None else acc
        groups = defaultdict(list)
        for e in entries:
            if e['ChanceOrQuestChance'] >= 0:      # negative chance: only drops while on the quest
                groups[e['groupid']].append(e)
        for g, es in groups.items():
            if g == 0:
                probs = [(e, e['ChanceOrQuestChance'] / 100) for e in es]
            else:
                expl = [e for e in es if e['ChanceOrQuestChance'] > 0]
                eq = [e for e in es if e['ChanceOrQuestChance'] == 0]
                left = max(0.0, 1 - sum(e['ChanceOrQuestChance'] for e in expl) / 100)
                probs = [(e, e['ChanceOrQuestChance'] / 100) for e in expl] + [(e, left / len(eq)) for e in eq]
            for e, p in probs:
                if p <= 0:
                    continue
                if e['mincountOrRef'] < 0:
                    if depth < 4:
                        expect(ref.get(-e['mincountOrRef'], []), mult * p * max(1, e['maxcount']), acc, depth + 1)
                else:
                    acc[e['item']] += mult * p * (e['mincountOrRef'] + e['maxcount']) / 2
        return acc

    mobs, used = [], set()
    for nid, n in npcs.items():
        nid = int(nid)
        c = ct.get(nid)
        if not c or not n['spawns'] or n['friendly']:
            continue                                   # not in the 1.12 data, never spawns, or a faction's NPC (guards, towns)
        if (n['rank'] or 0) not in (0, 1) or (c['type'] or 0) in (8, 12):
            continue                                   # rares, bosses, critters, non-combat pets
        zone, spawns = max(((int(z), k) for z, k in n['spawns'].items()), key=lambda x: x[1])
        a = area.get(zone)
        if not a or a['map_id'] not in (0, 1) or spawns < 8:
            continue                                   # instances and battlegrounds, or too few to farm
        drops = {i: round(k, 4) for i, k in expect(loot.get(c['loot_id'], [])).items()
                 if k >= 0.0005 and (items.get(i) or {}).get('class') != 12}
        skins = {i: round(k, 4) for i, k in expect(skin.get(c['skinning_loot_id'], [])).items() if k >= 0.0005} \
            if c['skinning_loot_id'] else {}
        used.update(drops, skins)
        coin = ((c['gold_min'] or 0) + (c['gold_max'] or 0)) / 2
        mobs.append({'npc_id': nid, 'name': n['name'], 'min_level': n['min'], 'max_level': n['max'],
                     'elite': (n['rank'] or 0) == 1, 'zone': a['name'], 'spawns': spawns,
                     'respawn_s': int(median(respawn[nid])) if respawn.get(nid) else 300,
                     'coin': round(coin), 'drops': drops, 'skin': skins})
    item_info = {i: {'name': items[i]['name'], 'quality': items[i]['quality'], 'class': items[i]['class'],
                     'bop': items[i]['bonding'] == 1, 'classic_vendor': items[i]['sell_price']}
                 for i in sorted(used) if i in items}
    Path(out).write_text(json.dumps({'source': 'VMaNGOS world_full_14_june_2021 (1.12 loot) + QuestieDB Forever NPCs',
                                     'mobs': mobs, 'items': item_info}, separators=(',', ':')))
    print(f'{len(mobs)} mobs, {len(item_info)} items')


if __name__ == '__main__':
    main(*sys.argv[1:4])

"""Read QuestieDB's Forever NPC table: name, levels, rank, spawn points per zone, main zone, friendliness."""
import json, re, sys
src, out = sys.argv[1], sys.argv[2]
text = open(src, encoding='utf-8').read()
body = text[text.index('npcData = [[return {') + len('npcData = [[return {'):]
tok = re.compile(r"""\s*(?:(?P<lb>\{)|(?P<rb>\})|(?P<comma>,)|(?P<eq>=)|\[(?P<key>-?\d+)\]|(?P<num>-?\d+(?:\.\d+)?(?:e-?\d+)?)|(?P<s1>'(?:[^'\\]|\\.)*')|(?P<s2>"(?:[^"\\]|\\.)*")|(?P<nil>nil)|(?P<b>true|false))""")
pos = 0
def nxt():
    global pos
    m = tok.match(body, pos)
    if not m: raise ValueError(body[pos:pos+60])
    pos = m.end(); return m
def val(m):
    if m.group('lb'): return table()
    if m.group('num') is not None: return float(m.group('num')) if '.' in m.group('num') or 'e' in m.group('num') else int(m.group('num'))
    if m.group('s1') or m.group('s2'): return (m.group('s1') or m.group('s2'))[1:-1].encode().decode('unicode_escape', 'ignore')
    if m.group('nil'): return None
    if m.group('b'): return m.group('b') == 'true'
    raise ValueError('bad ' + m.group(0))
def table():
    arr, d = [], {}
    while True:
        m = nxt()
        if m.group('rb'): return d if d else arr
        if m.group('comma'): continue
        if m.group('key') is not None:
            k = int(m.group('key')); nxt(); d[k] = val(nxt())
        else:
            v = val(m); arr.append(v)
            if d is not None and arr and d: pass
res = {}
while True:
    m = nxt()
    if m.group('rb'): break
    if m.group('comma'): continue
    k = int(m.group('key')); nxt(); v = val(nxt())
    if isinstance(v, dict): v = [v.get(i) for i in range(1, 16)]
    v = (v + [None] * 15)[:15]
    spawns = v[6] or {}
    res[k] = {'name': v[0], 'min': v[3], 'max': v[4], 'rank': v[5],
              'spawns': {str(z): len(p) for z, p in (spawns.items() if isinstance(spawns, dict) else [])},
              'zone': v[8], 'friendly': v[12]}
json.dump(res, open(out, 'w'))
print(len(res), 'npcs;', sum(1 for r in res.values() if r['spawns']), 'with spawns')

"""Build data/g3n_effects.json from Zoom Guitar Lab's local cache (%APPDATA%/GL).

    python tools/build_catalog.py [output.json]     # default: data/g3n_effects.json

Reads only local files (cache/AllZDL7_2.lst and the *.zd2 effect files); never touches MIDI.
The output contains text derived from Zoom's files, so it is generated locally and not published.
"""
import json, sys, glob, os, re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GL = os.path.expandvars(r'%APPDATA%/GL')
LST = GL + '/cache/AllZDL7_2.lst'
if not os.path.isfile(LST):
    sys.exit(f"Guitar Lab cache not found: {LST}\n"
             "Install Zoom Guitar Lab, connect the G3n once so it downloads the effect library, "
             "then run this script again.")
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'data' / 'g3n_effects.json'
OUT.parent.mkdir(parents=True, exist_ok=True)
t = open(LST, encoding='utf-8', errors='replace').read()
cat = json.JSONDecoder().raw_decode(t, t.index('{'))[0]
g3n = next(m for m in cat['models'] if m['modelName'] == 'G3n')
GROUPS = [b'DYNAMICS', b'FILTER', b'DRIVE', b'AMP', b'CABINET', b'MODULATION', b'SFX', b'DELAY', b'REVERB', b'PEDAL']

def chunk(b, tag):
    i = b.find(tag)
    if i < 0: return None
    n = int.from_bytes(b[i + 4:i + 8], 'little'); return b[i + 8:i + 8 + n]

def is_name(x):
    s = x.split(b'\0')[0]
    return 0 < len(s) <= 11 and all(32 <= c < 127 for c in s) and all(c == 0 for c in x[len(s):12])

PLAUSIBLE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 .+/#%&-]*$')  # no '_' (Output VP garbage is 'ut_VP.out')


def clean_params(recs):
    """Cut the list where its name sequence restarts (Gt GEQ 7 lists its params twice) and
    drop implausible names (Output VP yields a garbage entry)."""
    names = [r['name'] for r in recs]
    for k in range(1, len(names) // 2 + 1):
        if names[k:2 * k] == names[:k]:
            recs = recs[:k]
            break
    return [r for r in recs if PLAUSIBLE.match(r['name'])]


def param_table(b, name):
    nm = name.encode('latin1')[:11]
    for m in re.finditer(re.escape(nm + b'\0'), b):
        s = m.start()
        if s < 0x200 or not is_name(b[s:s + 12]): continue
        recs = []; p = s + 56
        while is_name(b[p:p + 12]) and len(recs) < 16:
            nm2 = b[p:p + 12].split(b'\0')[0].decode()
            mx = int.from_bytes(b[p + 12:p + 16], 'little', signed=True)
            df = int.from_bytes(b[p + 16:p + 20], 'little', signed=True)
            if not (0 < mx <= 100000 and 0 <= df <= mx): break
            recs.append({'name': nm2, 'max': mx, 'default': df}); p += 56
        if recs: return recs
    return []

zd2 = {}
for f in glob.glob(GL + '/*.zd2'):
    b = open(f, 'rb').read()
    eid = int.from_bytes(b[0x60:0x64], 'little')
    e = b.index(b'\0', 0x64); name = b[0x64:e].decode('latin1')
    g = re.search(b'|'.join(GROUPS), b[e:e + 48]); group = g.group().decode() if g else '?'
    prm = chunk(b, b'PRME'); expl = []
    if prm:
        try: expl = [{'name': x['name'], 'explanation': x.get('explanation', '')} for x in json.loads(prm.decode('utf-8', 'replace'))['Parameters']]
        except Exception: expl = [{'name': n, 'explanation': ''} for n in re.findall(r'"name":"([^"]*)"', prm.decode('latin1'))]
    tbl = param_table(b, name)
    if not tbl:
        best = []
        elf = b.find(b'\x7fELF')
        for s0 in range(max(elf, 0x200), len(b) - 112):
            if not is_name(b[s0:s0 + 12]) or not is_name(b[s0 + 56:s0 + 68]): continue
            nm0 = b[s0:s0 + 12].split(b'\x00')[0].decode('latin1')
            cand = param_table(b[:s0] + b[s0:], nm0) if False else None
            recs = []; q = s0 + 56
            while is_name(b[q:q + 12]) and len(recs) < 16:
                mx = int.from_bytes(b[q + 12:q + 16], 'little', signed=True); df = int.from_bytes(b[q + 16:q + 20], 'little', signed=True)
                if not (0 < mx <= 100000 and 0 <= df <= mx): break
                recs.append({'name': b[q:q + 12].split(b'\x00')[0].decode(), 'max': mx, 'default': df}); q += 56
            if len(recs) > len(best): best = recs; best_head = nm0
        tbl = best
    tbl = clean_params(tbl)
    params = []
    for i, r in enumerate(tbl):
        d = dict(r)
        if i < len(expl): d['long_name'] = expl[i]['name']; d['explanation'] = expl[i]['explanation']
        params.append(d)
    txe = chunk(b, b'TXE1')
    zd2[eid] = dict(name=name, group=group, version=b[0x59:0x5d].decode('ascii', 'replace'), file=os.path.basename(f),
                    description=(txe or b'').decode('utf-8', 'replace').strip(), params=params, prme_count=len(expl))

out = []
for ef in g3n['effects']:
    tid = int(ef['type'], 16); z = zd2[tid]
    out.append(dict(type_id=f'0x{tid:08X}', **z))
order = {g.decode(): i for i, g in enumerate(GROUPS)}
out.sort(key=lambda x: (order.get(x['group'], 99), x['name']))
json.dump({'model': 'G3n', 'modelId': g3n['modelId'], 'source': 'Guitar Lab cache %APPDATA%/GL', 'effects': out},
          open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
from collections import Counter
print('wrote', OUT)
print('effects', len(out), Counter(x['group'] for x in out))
bad = [(x['name'], len(x['params']), x['prme_count']) for x in out if len(x['params']) < x['prme_count'] or not x['params']]
print('table shorter than PRME:', len(bad), bad[:12])
for x in out[::25]: print(x['type_id'], x['group'], x['name'], [(p['name'], p['max'], p['default']) for p in x['params']])

"""Research script (offline, does not touch the pedal): print PTCF patch structure from the latest
backups/*.json to work out the EDTB bit layout. Needs data/g3n_effects.json and a backup.

    python tools/dev/edtb_probe.py
"""
import json
import glob
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from backup import unpack7  # noqa: E402

cat = json.load(open(ROOT / "data" / "g3n_effects.json", encoding="utf-8"))
by_id = {int(e["type_id"], 16): e for e in cat["effects"]}

path = sorted(glob.glob(str(ROOT / "backups" / "*.json")))[-1]
patches = json.load(open(path))["patches"]
for p in patches[:3] + patches[3:4]:
    raw = bytes.fromhex(p["raw"])
    pl = unpack7(raw[9:-5])
    n_fx = int.from_bytes(pl[12:16], "little")
    ids = [int.from_bytes(pl[0x24 + 4 * i:0x28 + 4 * i], "little") for i in range(n_fx)]
    print(f"\n##### #{p['n']} {p['name']!r} fx={n_fx} len={int.from_bytes(pl[4:8], 'little')}")
    i = pl.find(b"EDTB")
    ln = int.from_bytes(pl[i + 4:i + 8], "little")
    ed = pl[i + 8:i + 8 + ln]
    for k in range(n_fx):
        rec = ed[24 * k:24 * (k + 1)]
        v = int.from_bytes(rec, "little")
        on = v & 1
        eid = (v >> 1) & ((1 << 28) - 1)
        e = by_id.get(ids[k])
        print(f" slot{k}: list_id=0x{ids[k]:08X} edtb_id=0x{eid:08X} on={on} {e['name'] if e else '?'} "
              f"{[(q['name'], q['max'], q['default']) for q in e['params']] if e else ''}")
        rest = v >> 29
        print("   rest bits LSB-first:", format(rest, "0163b")[::-1])
        for w in (8, 12):
            vals = [(rest >> (w * j)) & ((1 << w) - 1) for j in range(160 // w)]
            print(f"   as {w}-bit:", vals)
    j = pl.find(b"PPRM")
    print(" PPRM:", pl[j:j + 24].hex(" "))

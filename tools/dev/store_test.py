"""Research script. WRITES TO THE PEDAL, only to patch 149 (expected to be empty): whole-patch write, effect-type
change and auto-save store, then restores patch 149 from backups/*.json. Needs a backup made by tools/backup.py
(or the backup_all tool). Close Guitar Lab first.

    python tools/dev/store_test.py
"""
import glob
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from g3n.protocol import G3n, Patch, pack7, unpack7  # noqa: E402

TARGET, NEIGHBOUR = 149, 148
bk = json.load(open(sorted(glob.glob(str(ROOT / "backups" / "*.json")))[-1]))["patches"]


def payload_of(n):
    raw = bytes.fromhex(bk[n]["raw"])
    length = raw[7] | (raw[8] << 7)
    return unpack7(raw[9:-5])[:length]


def show(tag, p):
    print(f"{tag}: name={p.name!r} n_fx={p.n_fx} " + " | ".join(f"{k}:{'on' if s.on else 'off'} 0x{s.effect_id:08X}" for k, s in enumerate(p.slots)))


def autosave_via(dev, neighbour):
    dev.incoming.clear()
    dev.select(neighbour)
    dev._collect(1.5)
    saves = [m for m in dev.incoming if len(m) > 4 and m[3] == 0x45]
    for m in saves:
        print("   45 header:", m[:13].hex(" "))
    return saves


raw0 = bytes.fromhex(bk[0]["raw"])
assert pack7(unpack7(raw0[9:-5]))[:len(raw0[9:-5])] == raw0[9:-5], "pack7 roundtrip failed"
print("pack7 roundtrip OK")

with G3n() as dev:
    orig = dev.current_program()
    print("current program:", orig)
    try:
        dev.select(TARGET)
        show("#149 before", dev.read_current())

        test = Patch.parse(payload_of(2))
        test.name = "CLAUDETEST"
        dev.write_current(test)
        back = dev.read_current()
        show("after 28 write", back)
        diff = [i for i in range(min(len(back.payload), len(test.payload))) if back.payload[i] != test.payload[i]]
        print("   payload identical:", not diff and len(back.payload) == len(test.payload), "diff@", diff[:10])

        dev.set_effect(4, 0x090000A0)  # Plate -> Church
        show("after set_effect slot4", dev.read_current())

        saves = autosave_via(dev, NEIGHBOUR)
        stored, _ = dev.read_stored(TARGET)
        show("#149 stored", stored)
        print("   stored OK:", stored.name == "CLAUDETEST" and stored.slots[4].effect_id == 0x090000A0)

        # restore #149 to its backup (Empty)
        dev.select(TARGET)
        dev.write_current(Patch.parse(payload_of(TARGET)))
        autosave_via(dev, NEIGHBOUR)
        restored, _ = dev.read_stored(TARGET)
        print("#149 restored to backup:", bytes(restored.payload) == payload_of(TARGET), repr(restored.name))
    finally:
        dev.select(orig)
        print("back to program", dev.current_program())

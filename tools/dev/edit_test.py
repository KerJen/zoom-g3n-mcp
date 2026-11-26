"""Research script. WRITES TO THE PEDAL: changes one parameter and the on/off state of one slot in the
CURRENT edit buffer (each verified by re-reading), then restores them. With AUTO SAVE on, the edit may
persist if the patch is switched mid-run. Close Guitar Lab first.

    python tools/dev/edit_test.py [slot]
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from backup import ports, request, unpack7  # noqa: E402

import mido  # noqa: E402

HDR = [0x52, 0x00, 0x6E]
cat = {int(e["type_id"], 16): e for e in json.load(open(ROOT / "data" / "g3n_effects.json", encoding="utf-8"))["effects"]}


def to7(v, n=5):
    return [(v >> (7 * i)) & 0x7F for i in range(n)]


def read_current(inp, out):
    r = request(inp, out, [0x29], 0x28)
    return unpack7(r[4:])  # 52 00 6E 28 | packed (no crc)


def slots(pl):
    n = int.from_bytes(pl[12:16], "little")
    i = pl.find(b"EDTB")
    ed = pl[i + 8:i + 8 + 24 * n]
    res = []
    for k in range(n):
        v = int.from_bytes(ed[24 * k:24 * k + 24], "little")
        eid = (v >> 1) & ((1 << 28) - 1)
        params = [(v >> (30 + 12 * j)) & 0xFFF for j in range(13)]
        e = cat.get(eid)
        np_ = len(e["params"]) if e else 0
        res.append({"slot": k, "on": v & 1, "id": f"0x{eid:08X}", "name": e["name"] if e else "?",
                    "params": dict(zip([p["name"] for p in e["params"]], params[:np_])) if e else params[:4]})
    return res


def send(out, body):
    out.send(mido.Message("sysex", data=HDR + body))
    time.sleep(0.15)


def set_param(out, slot, param, value):
    send(out, [0x64, 0x03, 0x00, slot, param] + to7(value))


if __name__ == "__main__":
    inp, out = ports()
    try:
        request(inp, out, [0x50], 0x00)
        before = slots(read_current(inp, out))
        for s in before:
            print("BEFORE", s)
        slot = int(sys.argv[1]) if len(sys.argv) > 1 else 4
        name0 = list(before[slot]["params"])[3]
        orig = before[slot]["params"][name0]
        test_val = 70 if orig != 70 else 60
        print(f"\n-- set slot{slot} param#5 ({name0}) {orig} -> {test_val}")
        set_param(out, slot, 5, test_val)
        s = slots(read_current(inp, out))[slot]
        print("   read back:", s["params"][name0], "OK" if s["params"][name0] == test_val else "MISMATCH")
        print(f"-- restore {name0} -> {orig}")
        set_param(out, slot, 5, orig)
        print("   read back:", slots(read_current(inp, out))[slot]["params"][name0])
        print(f"-- slot{slot} OFF")
        set_param(out, slot, 0, 0)
        print("   on =", slots(read_current(inp, out))[slot]["on"])
        print(f"-- slot{slot} ON")
        set_param(out, slot, 0, 1)
        print("   on =", slots(read_current(inp, out))[slot]["on"])
        after = slots(read_current(inp, out))
        print("\nunchanged overall:", after == before)
    finally:
        request(inp, out, [0x51], 0x00)
        inp.close()
        out.close()

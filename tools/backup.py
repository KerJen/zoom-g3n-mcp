"""Read every patch from the G3n (read-only) and save raw SysEx replies to backups/.

    python tools/backup.py                # read patches 0..149 with the default address layout
    python tools/backup.py --test 2 128   # read selected patch numbers and print names only
"""
import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import mido

ROOT = Path(__file__).resolve().parent.parent
HDR = [0x52, 0x00, 0x6E]


def unpack7(data):
    out = bytearray()
    for i in range(0, len(data), 8):
        hi = data[i]
        for k, b in enumerate(data[i + 1:i + 8]):
            out.append(b | (0x80 if hi & (1 << (6 - k)) else 0))
    return bytes(out)


def ports():
    i = next(n for n in mido.get_input_names() if "ZOOM" in n.upper())
    o = next(n for n in mido.get_output_names() if "ZOOM" in n.upper())
    return mido.open_input(i), mido.open_output(o)


def request(inp, out, body, want_cmd, timeout=1.5):
    for _ in inp.iter_pending():
        pass
    out.send(mido.Message("sysex", data=HDR + body))
    end = time.time() + timeout
    while time.time() < end:
        for m in inp.iter_pending():
            if m.type == "sysex" and len(m.data) > 3 and m.data[3] == want_cmd:
                return bytes(m.data)
        time.sleep(0.003)
    return None


def addr_bytes(n, layout):
    if layout == "lo":      # 09 00 00 n  (n < 128)
        return [0x00, 0x00, n & 0x7F]
    if layout == "split":   # 09 00 hi lo
        return [0x00, n >> 7, n & 0x7F]
    if layout == "bank3":   # 09 00 bank idx, 3 patches per bank
        return [0x00, n // 3, n % 3]
    raise ValueError(layout)


def patch_name(data):
    """data = SysEx body without F0/F7, reply to 0x09 (cmd 0x08)."""
    payload = unpack7(data[9:-5])  # 52 00 6E 08 a b c len_lo len_hi | packed | 5-byte crc
    if payload[:4] != b"PTCF":
        return None, payload
    return payload[0x1A:0x24].decode("latin1"), payload


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", type=int, nargs="*")
    ap.add_argument("--layout", default="bank3", choices=["lo", "split", "bank3"])
    ap.add_argument("--count", type=int, default=150)
    a = ap.parse_args()
    inp, out = ports()
    try:
        request(inp, out, [0x50], 0x00)  # editor mode on
        nums = a.test if a.test else range(a.count)
        results = []
        for n in nums:
            r = request(inp, out, [0x09] + addr_bytes(n, a.layout), 0x08)
            if r is None:
                print(f"#{n:3d}: no reply")
                results.append({"n": n, "raw": None})
                continue
            name, _ = patch_name(r)
            print(f"#{n:3d}: echo={r[4:7].hex(' ')} name={name!r} len={len(r)}")
            results.append({"n": n, "name": name, "raw": r.hex()})
        if not a.test:
            d = ROOT / "backups"
            d.mkdir(exist_ok=True)
            p = d / f"g3n_all_patches_{datetime.now():%Y%m%d_%H%M%S}.json"
            p.write_text(json.dumps({"model": "G3n", "fw": "2.20", "layout": a.layout, "patches": results}, indent=1), encoding="utf-8")
            print("saved", p)
    finally:
        request(inp, out, [0x51], 0x00)  # editor mode off
        inp.close()
        out.close()

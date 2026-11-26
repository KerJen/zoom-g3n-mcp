"""Research script (offline, does not touch the pedal): unpack 7-bit SysEx payloads from a
logs/probe_*.jsonl file written by tools/probe.py and hex-dump them.

    python tools/dev/decode_log.py logs/probe_<timestamp>.jsonl
"""
import json
import sys


def unpack7(data):
    """Zoom 7-bit packing: 1 byte of high bits followed by up to 7 data bytes.

    Bit order: the first data byte takes bit 6 of the high-bit byte (MSB first).
    """
    out = bytearray()
    i = 0
    while i < len(data):
        hi = data[i]
        chunk = data[i + 1:i + 8]
        for k, b in enumerate(chunk):
            out.append(b | (0x80 if hi & (1 << (6 - k)) else 0))
        i += 8
    return bytes(out)


def dump(b, width=16):
    for off in range(0, len(b), width):
        row = b[off:off + width]
        asc = "".join(chr(c) if 32 <= c < 127 else "." for c in row)
        print(f"{off:04X}  {' '.join(f'{c:02X}' for c in row):<{width * 3}} {asc}")


if __name__ == "__main__":
    path = sys.argv[1]
    for line in open(path, encoding="utf-8"):
        rec = json.loads(line)
        raw = bytes.fromhex(rec["hex"])
        if rec["dir"] != "in" or len(raw) < 40:
            continue
        cmd = raw[4]
        print(f"\n=== {rec['note']}  cmd=0x{cmd:02X}  raw={len(raw)} bytes  head={raw[:12].hex(' ')}")
        start = raw.find(b"\x00PTCF") if cmd == 0x28 else 5
        if cmd == 0x08:
            start = 10  # F0 52 00 6E 08 | b0 b1 b2 | len_lo len_hi | packed...
        payload = unpack7(raw[start:-1])
        print(f"unpacked {len(payload)} bytes")
        dump(payload)

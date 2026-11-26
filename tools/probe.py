"""Read-only protocol probe for the Zoom G3n over USB MIDI.

Sends only identity / editor-mode / read requests, never a patch write or store,
and logs every message the pedal returns. Run with Guitar Lab closed.

    python tools/probe.py            # probe sequence
    python tools/probe.py --listen 30  # editor mode on, log what the pedal sends for 30 s
"""
import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import mido

LOG = Path(__file__).resolve().parent.parent / "logs"


def hexs(data):
    return " ".join(f"{b:02X}" for b in data)


def find_ports():
    ins = [n for n in mido.get_input_names() if "ZOOM" in n.upper()]
    outs = [n for n in mido.get_output_names() if "ZOOM" in n.upper()]
    if not ins or not outs:
        raise SystemExit(f"Zoom MIDI port not found. IN={mido.get_input_names()} OUT={mido.get_output_names()}")
    return ins[0], outs[0]


class Session:
    def __init__(self):
        self.in_name, self.out_name = find_ports()
        self.inp = mido.open_input(self.in_name)
        self.out = mido.open_output(self.out_name)
        LOG.mkdir(exist_ok=True)
        self.log_path = LOG / f"probe_{datetime.now():%Y%m%d_%H%M%S}.jsonl"
        self.log = self.log_path.open("w", encoding="utf-8")
        print(f"ports: IN={self.in_name!r} OUT={self.out_name!r}; log -> {self.log_path}")

    def record(self, direction, msg, note=""):
        raw = msg.bytes()
        self.log.write(json.dumps({"t": time.time(), "dir": direction, "note": note, "hex": hexs(raw)}) + "\n")
        self.log.flush()

    def drain(self, seconds, note=""):
        got = []
        end = time.time() + seconds
        while time.time() < end:
            for msg in self.inp.iter_pending():
                self.record("in", msg, note)
                got.append(msg)
            time.sleep(0.005)
        return got

    def send_sysex(self, body, note, wait=0.6):
        """body = bytes between F0 and F7."""
        msg = mido.Message("sysex", data=body)
        self.record("out", msg, note)
        self.out.send(msg)
        got = self.drain(wait, note)
        print(f"\n>> {note}: F0 {hexs(body)} F7")
        if not got:
            print("   (no reply)")
        for m in got:
            raw = m.bytes()
            tail = f" ... ({len(raw)} bytes)" if len(raw) > 48 else ""
            print(f"<< {hexs(raw[:48])}{tail}")
        return got

    def close(self):
        self.inp.close()
        self.out.close()
        self.log.close()


def probe(s, model):
    s.drain(0.3, "pre-drain")
    s.send_sysex([0x7E, 0x7F, 0x06, 0x01], "identity request")
    hdr = [0x52, 0x00, model]
    s.send_sysex(hdr + [0x50], "editor mode on")
    s.send_sysex(hdr + [0x33], "request current program", 0.8)
    s.send_sysex(hdr + [0x29], "request current patch", 1.5)
    s.send_sysex(hdr + [0x09, 0x00, 0x00, 0x00], "request patch #0", 1.5)
    s.send_sysex(hdr + [0x51], "editor mode off")


def listen(s, model, seconds):
    s.send_sysex([0x52, 0x00, model, 0x50], "editor mode on")
    print(f"\nListening {seconds}s: turn knobs, toggle effects, switch patches on the pedal...")
    end = time.time() + seconds
    while time.time() < end:
        for msg in s.inp.iter_pending():
            s.record("in", msg, "listen")
            raw = msg.bytes()
            print(f"<< {hexs(raw[:48])}{' ...' if len(raw) > 48 else ''} ({len(raw)} bytes)")
        time.sleep(0.005)
    s.send_sysex([0x52, 0x00, model, 0x51], "editor mode off")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=lambda x: int(x, 0), default=0x6E, help="model byte after F0 52 00 (default 0x6E)")
    ap.add_argument("--listen", type=float, default=0, help="seconds to log pedal-originated messages")
    a = ap.parse_args()
    sess = Session()
    try:
        if a.listen:
            listen(sess, a.model, a.listen)
        else:
            probe(sess, a.model)
    finally:
        sess.close()

"""Amp shoot-out: for each candidate amp, re-amp the dry clip, tune its main knobs towards the reference, and
render a clip of its best setting. Works on the edit buffer only; the original amp settings are restored at the end
unless --keep-best is given.

    python tools/dev/amp_shootout.py --ref <ref.wav> --ref-start 43 --ref-end 58 [--keep-best]
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
from g3n import catalog as cat  # noqa: E402
from g3n.protocol import G3n, Patch  # noqa: E402
from reamp import reamp  # noqa: E402
from tone_match import distance, features  # noqa: E402

AMP_SLOT = 2
CANDIDATES = {
    "Recti ORG": ({"Mode": 1, "Bass": 65, "MID": 55, "Treble": 65, "PRSNC": 55, "Gain": 65, "VOL": 70},
                  [("Mode", [0, 1]), ("Gain", [55, 65, 75]), ("Bass", [55, 65, 75]), ("MID", [45, 55, 65]),
                   ("Treble", [55, 65, 75]), ("PRSNC", [45, 55, 65])]),
    "MS 800": ({"Input": 1, "Bass": 65, "MID": 60, "Treble": 65, "PRSNC": 55, "Gain": 75, "VOL": 70},
               [("Gain", [65, 75, 85]), ("Bass", [55, 65, 75]), ("MID", [50, 60, 70]),
                ("Treble", [55, 65, 75]), ("PRSNC", [45, 55, 65])]),
    "KRAMPUS": ({"Gain": 60, "Bass": 65, "MID": 55, "Treble": 60, "PRSNC": 50, "VOL": 60, "CNTRL": 0},
                [("Gain", [50, 60, 70]), ("Bass", [55, 65, 75]), ("MID", [45, 55, 65]),
                 ("Treble", [50, 60, 70]), ("PRSNC", [40, 50, 60])]),
    "BG MK3": ({"Bass": 60, "MID": 60, "Treble": 55, "PRSNC": 50, "Gain1": 70, "Gain2": 70, "VOL": 70},
               [("Gain2", [60, 70, 80]), ("Bass", [50, 60, 70]), ("MID", [50, 60, 70]),
                ("Treble", [45, 55, 65]), ("PRSNC", [40, 50, 60])]),
}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", required=True)
    ap.add_argument("--ref-start", type=float, default=0)
    ap.add_argument("--ref-end", type=float, default=None)
    ap.add_argument("--gain", type=float, default=3.0)
    ap.add_argument("--keep-best", action="store_true")
    a = ap.parse_args()
    ry, rsr = sf.read(a.ref, always_2d=True)
    ry = ry.mean(axis=1)[int(a.ref_start * rsr):int(a.ref_end * rsr) if a.ref_end else None]
    target = features(ry, rsr)
    di_clip = ROOT / "recordings" / "di_clip.wav"
    wet = ROOT / "recordings" / "match_eval.wav"
    results = {}
    with G3n() as dev:
        original = Patch.parse(bytes(dev.read_current().payload))

        def evaluate():
            reamp(str(di_clip), str(wet), a.gain)
            y, s = sf.read(wet)
            f = features(y[int(0.5 * s):], s)
            return distance(f, target), f

        d0, f0 = evaluate()
        results[cat.slot_effect_name(original.slots[AMP_SLOT])] = {"dist": d0, "settings": "current"}
        print(f"current amp {cat.slot_effect_name(original.slots[AMP_SLOT])}: dist {d0:.2f}", flush=True)
        for amp, (start, search) in CANDIDATES.items():
            e = cat.find_effect(amp)
            dev.write_current(original)
            dev.set_effect(AMP_SLOT, e.type_id)
            for pn, v in start.items():
                dev.set_param(AMP_SLOT, e.find_param(pn), v)
            dev.set_on(AMP_SLOT, True)
            got = dev.read_current().slots[AMP_SLOT]
            if got.effect_id != e.type_id or all(v == 0 for v in got.params[:len(e.params)]):
                print(f"{amp}: not available on the pedal, skipped", flush=True)
                continue
            if dev.read_current().slots[AMP_SLOT + 1].effect_id != 1:
                print(f"{amp}: warning, next slot is no longer linked", flush=True)
            settings = dict(start)
            best, _ = evaluate()
            for pn, cands in search:
                i = e.find_param(pn)
                tried = {settings[pn]: best}
                for v in cands:
                    if v in tried:
                        continue
                    dev.set_param(AMP_SLOT, i, v)
                    tried[v], _ = evaluate()
                vb = min(tried, key=tried.get)
                dev.set_param(AMP_SLOT, i, vb)
                settings[pn], best = vb, tried[vb]
            d, f = evaluate()
            out = ROOT / "recordings" / f"clip_amp_{amp.replace(' ', '_')}.wav"
            sf.write(out, sf.read(wet)[0].astype(np.float32), 44100)
            results[amp] = {"dist": d, "settings": settings, "features": {k: round(v, 1) for k, v in f.items()},
                            "clip": str(out), "payload": bytes(dev.read_current().payload).hex()}
            print(f"{amp}: dist {d:.2f} settings {settings}", flush=True)
        ranked = sorted(results.items(), key=lambda kv: kv[1]["dist"])
        print("RANKING", [(k, round(v["dist"], 2)) for k, v in ranked], flush=True)
        best_name, best = ranked[0]
        if a.keep_best and best.get("payload"):
            dev.write_current(Patch.parse(bytes.fromhex(best["payload"])))
            print("edit buffer set to", best_name, flush=True)
        else:
            dev.write_current(original)
            print("edit buffer restored to original", flush=True)
    (ROOT / "recordings" / "amp_shootout.json").write_text(
        json.dumps({k: {kk: vv for kk, vv in v.items()} for k, v in results.items()}, indent=1), encoding="utf-8")

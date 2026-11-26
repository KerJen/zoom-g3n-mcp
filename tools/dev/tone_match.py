"""Closed-loop tone matching: re-amp a dry riff through the pedal, measure, and tune parameters towards a reference.

    python tools/dev/tone_match.py --di recordings/di_riff_44k.wav --ref <ref_stem.wav> --ref-start 43 --ref-end 58

Edits only the pedal's edit buffer (current patch); it does not store anything. Logs every evaluation to
recordings/tone_match_log.jsonl and leaves the best settings in the edit buffer.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from g3n import catalog as cat  # noqa: E402
from g3n.protocol import G3n  # noqa: E402
from reamp import reamp  # noqa: E402
from tone_metrics import analyse  # noqa: E402

BANDS = ["60-120", "120-250", "250-500", "500-1000", "1000-2000", "2000-4000", "4000-8000"]


def features(y, sr):
    r = analyse(y, sr)
    p = r["band_profile_db"]
    ref = p["2000-4000"]
    f = {b: p[b] - ref for b in BANDS}
    f["fizz"] = r["fizz_index_db"]
    f["crest"] = r["crest_db_median"]
    return f


def distance(f, target):
    d = sum((f[b] - target[b]) ** 2 for b in BANDS) + (f["fizz"] - target["fizz"]) ** 2 + 0.5 * (f["crest"] - target["crest"]) ** 2
    return float(np.sqrt(d))


def best_window(path, seconds):
    y, sr = sf.read(path)
    w = int(seconds * sr)
    e = np.convolve(y ** 2, np.ones(sr // 10), "same")
    starts = range(0, len(y) - w, sr // 2)
    s = max(starts, key=lambda s0: e[s0:s0 + w].mean())
    return y[s:s + w], sr


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--di", required=True)
    ap.add_argument("--ref", required=True)
    ap.add_argument("--ref-start", type=float, default=0)
    ap.add_argument("--ref-end", type=float, default=None)
    ap.add_argument("--gain", type=float, default=3.0)
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--space", help="JSON list of steps: {slot, effect|'*', param, values} or {slot, swap:[names], params:{}}")
    a = ap.parse_args()

    ry, rsr = sf.read(a.ref, always_2d=True)
    ry = ry.mean(axis=1)[int(a.ref_start * rsr):int(a.ref_end * rsr) if a.ref_end else None]
    target = features(ry, rsr)
    print("target", {k: round(v, 1) for k, v in target.items()}, flush=True)

    clip, sr = best_window(a.di, a.seconds)
    di_clip = ROOT / "recordings" / "di_clip.wav"
    sf.write(di_clip, clip.astype(np.float32), sr)
    wet = ROOT / "recordings" / "match_eval.wav"
    log = open(ROOT / "recordings" / "tone_match_log.jsonl", "a", encoding="utf-8")

    # (slot, effect, param, candidates)
    SPACE = [
        (5, "ParaEQ", "FREQ", [10, 11, 12, 13, 14, 15]),
        (5, "ParaEQ", "Gain", [8, 12, 16]),
        (2, "DZ DRV", "Bass", [42, 55, 68, 80]),
        (2, "DZ DRV", "Deep", [25, 45, 65, 85]),
        (2, "DZ DRV", "MID", [30, 45, 60]),
        (2, "DZ DRV", "MID CUT", [0, 25, 50]),
        (4, "RCT4x12", "Lo", [45, 65, 85]),
        (4, "RCT4x12", "Hi", [45, 60, 75, 90]),
        (2, "DZ DRV", "Treble", [55, 68, 80, 92]),
        (2, "DZ DRV", "PRSNC", [50, 62, 75, 90]),
        (1, "TS Drive", "Tone", [55, 70, 85]),
        (0, "ParaEQ", "Gain", [10, 16, 24]),
        (2, "DZ DRV", "Gain", [46, 56, 66]),
    ]

    with G3n() as dev:
        p0 = dev.read_current()
        print("patch", p0.name, cat.chain(p0), flush=True)

        def current(slot, eff, prm):
            e = cat.find_effect(eff)
            return dev.read_current().slots[slot].params[e.find_param(prm)]

        def evaluate(tag):
            reamp(str(di_clip), str(wet), a.gain)
            y, s = sf.read(wet)
            f = features(y[int(0.5 * s):], s)
            d = distance(f, target)
            log.write(json.dumps({"t": time.time(), "tag": tag, "dist": d, "f": f}) + "\n")
            log.flush()
            return d, f

        base_d, base_f = evaluate("baseline")
        print(f"baseline dist {base_d:.2f}", {k: round(v, 1) for k, v in base_f.items()}, flush=True)
        best_d = base_d
        if a.space:
            SPACE = []
            for s in json.loads(Path(a.space).read_text(encoding="utf-8")):
                if "swap" in s:
                    SPACE.append((s["slot"], "SWAP", s["swap"], s.get("params", {})))
                else:
                    SPACE.append((s["slot"], s.get("effect", "*"), s["param"], s["values"]))
        for slot, eff, prm, cands in SPACE:
            if eff == "SWAP":
                orig_id = dev.read_current().slots[slot].effect_id
                results = {cat.effect_by_id(orig_id).name: best_d}
                for name in prm:
                    if name in results:
                        continue
                    e2 = cat.find_effect(name)
                    dev.set_effect(slot, e2.type_id)
                    for pn, v in cands.items():
                        dev.set_param(slot, e2.find_param(pn), v)
                    dev.set_on(slot, True)
                    d, f = evaluate(f"swap slot{slot}={name}")
                    results[name] = d
                win = min(results, key=results.get)
                e2 = cat.find_effect(win)
                dev.set_effect(slot, e2.type_id)
                for pn, v in cands.items():
                    dev.set_param(slot, e2.find_param(pn), v)
                dev.set_on(slot, True)
                best_d = results[win]
                print(f"slot {slot} swap -> {win}  dist {best_d:.2f}  tried {dict((k, round(v, 2)) for k, v in results.items())}", flush=True)
                continue
            if eff == "*":
                e = cat.effect_by_id(dev.read_current().slots[slot].effect_id)
                eff = e.name
            e = cat.find_effect(eff)
            idx = e.find_param(prm)
            cur = current(slot, eff, prm)
            results = {cur: best_d}
            for v in cands:
                if v == cur:
                    continue
                dev.set_param(slot, idx, v)
                d, f = evaluate(f"{eff}.{prm}={v}")
                results[v] = d
            v_best = min(results, key=results.get)
            dev.set_param(slot, idx, v_best)
            best_d = results[v_best]
            print(f"{eff}.{prm}: {cur} -> {v_best}  dist {best_d:.2f}  tried {dict((k, round(v, 2)) for k, v in results.items())}", flush=True)
        final_d, final_f = evaluate("final")
        print(f"final dist {final_d:.2f}", {k: round(v, 1) for k, v in final_f.items()}, flush=True)
        p1 = dev.read_current()
        for k, s in enumerate(p1.slots):
            e = cat.effect_by_id(s.effect_id)
            names = [q["name"] for q in e.params] if e else []
            print(f"slot {k}: {cat.slot_effect_name(s):<9} " + ", ".join(f"{n}={v}" for n, v in zip(names, s.params)), flush=True)

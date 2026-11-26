"""Re-amp a dry guitar take through the pedal and record the result.

Wiring (Roland Rubix22 example): interface OUT R -> pedal INPUT, pedal OUTPUT -> interface IN 2.
The dry take is played on the right output only and the pedal's return is read from input 2 (right channel).

    python tools/dev/reamp.py recordings/di_riff.wav recordings/reamp_x.wav [--gain -6] [--out-dev Speakers] [--in-dev Line]
"""
import argparse

import numpy as np
import sounddevice as sd
import soundfile as sf


def find(name_part, kind, hostapi="Windows WDM-KS"):
    for i, d in enumerate(sd.query_devices()):
        if name_part.lower() in d["name"].lower() and sd.query_hostapis(d["hostapi"])["name"] == hostapi \
                and d[f"max_{kind}_channels"] > 0:
            return i
    raise SystemExit(f"{kind} device containing {name_part!r} ({hostapi}) not found")


def reamp(di_path, out_path, gain_db=-6.0, out_dev="Speakers (Rubix22)", in_dev="Line (Rubix22)",
          out_channel=1, in_channel=1):
    di, sr = sf.read(di_path, always_2d=True)
    di = di[:, 0] * (10 ** (gain_db / 20))
    pre, post = int(0.5 * sr), int(1.0 * sr)
    play = np.zeros((pre + len(di) + post, 2), dtype=np.float32)
    play[pre:pre + len(di), out_channel] = di
    o, i = find(out_dev, "output"), find(in_dev, "input")
    rec = sd.playrec(play, samplerate=sr, channels=2, device=(i, o), blocking=True)
    wet = rec[:, in_channel]
    sf.write(out_path, wet.astype(np.float32), sr)
    peak = 20 * np.log10(np.abs(wet).max() + 1e-12)
    rms = 20 * np.log10(np.sqrt((wet[pre:pre + len(di)] ** 2).mean()) + 1e-12)
    return {"file": out_path, "peak_dbfs": round(peak, 1), "rms_dbfs": round(rms, 1)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("di")
    ap.add_argument("out")
    ap.add_argument("--gain", type=float, default=-6.0, help="digital gain of the dry take in dB")
    ap.add_argument("--out-dev", default="Speakers (Rubix22)", help="part of the output device name")
    ap.add_argument("--in-dev", default="Line (Rubix22)", help="part of the input device name")
    ap.add_argument("--out-channel", type=int, default=1, help="0 = left, 1 = right output feeding the pedal")
    ap.add_argument("--in-channel", type=int, default=1, help="0 = left, 1 = right input fed by the pedal")
    a = ap.parse_args()
    print(reamp(a.di, a.out, a.gain, a.out_dev, a.in_dev, a.out_channel, a.in_channel))

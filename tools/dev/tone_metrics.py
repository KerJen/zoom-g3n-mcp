"""Tone metrics for a guitar recording (or an isolated guitar stem), for comparing a patch with a reference.

    python tools/dev/tone_metrics.py <file.wav> [--channel L|R|mix] [--start s] [--end s]

Prints, over the parts where the guitar is playing:
  * band energy profile (dB relative to the loudest band) in guitar-relevant bands
  * fizz index: energy 5-9 kHz relative to 1.5-4 kHz (higher = more sand/fizz)
  * mud index: energy 200-400 Hz relative to 1.5-4 kHz
  * spectral flatness 2-8 kHz (0..1, higher = noisier, "fuzzier")
  * crest factor of 20 ms frames (dB, higher = more transient/attack left after distortion)
  * noise floor of the quietest second and its dominant frequencies
"""
import argparse

import numpy as np
import soundfile as sf

BANDS = [(60, 120), (120, 250), (250, 500), (500, 1000), (1000, 2000), (2000, 4000), (4000, 8000), (8000, 12000)]


def band_db(power, freqs, lo, hi):
    m = (freqs >= lo) & (freqs < hi)
    return 10 * np.log10(power[m].sum() + 1e-20)


def analyse(y, sr):
    frame = int(0.05 * sr)
    n = len(y) // frame
    fr = y[: n * frame].reshape(n, frame)
    rms_db = 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1)) + 1e-12)
    active = rms_db > (rms_db.max() - 20)
    nfft = 8192
    win = np.hanning(nfft)
    acc = np.zeros(nfft // 2 + 1)
    flats = []
    hop = nfft // 2
    freqs = np.fft.rfftfreq(nfft, 1 / sr)
    hf = (freqs >= 2000) & (freqs < 8000)
    for start in range(0, len(y) - nfft, hop):
        idx = (start + nfft // 2) // frame
        if idx >= n or not active[idx]:
            continue
        S = np.abs(np.fft.rfft(y[start:start + nfft] * win)) ** 2
        acc += S
        s = S[hf] + 1e-20
        flats.append(np.exp(np.mean(np.log(s))) / np.mean(s))
    prof = {f"{lo}-{hi}": band_db(acc, freqs, lo, hi) for lo, hi in BANDS}
    top = max(prof.values())
    prof = {k: round(v - top, 1) for k, v in prof.items()}
    pres = band_db(acc, freqs, 1500, 4000)
    fizz = band_db(acc, freqs, 5000, 9000) - pres
    mud = band_db(acc, freqs, 200, 400) - pres
    f20 = int(0.02 * sr)
    m20 = len(y) // f20
    seg = y[: m20 * f20].reshape(m20, f20)
    act20 = 20 * np.log10(np.sqrt((seg ** 2).mean(axis=1)) + 1e-12)
    act20 = act20 > act20.max() - 20
    crest = 20 * np.log10(np.abs(seg[act20]).max(axis=1) / (np.sqrt((seg[act20] ** 2).mean(axis=1)) + 1e-12))
    return {
        "active_seconds": round(active.sum() * 0.05, 1),
        "band_profile_db": prof,
        "fizz_index_db": round(fizz, 1),
        "mud_index_db": round(mud, 1),
        "flatness_2_8k": round(float(np.median(flats)), 3) if flats else None,
        "crest_db_median": round(float(np.median(crest)), 1),
    }


def noise_floor(y, sr):
    secs = len(y) // sr
    rms = [np.sqrt((y[i * sr:(i + 1) * sr] ** 2).mean()) for i in range(secs)]
    q = int(np.argmin(rms))
    seg = y[q * sr:(q + 1) * sr]
    S = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    f = np.fft.rfftfreq(len(seg), 1 / sr)
    peaks = [f"{f[i]:.0f}Hz" for i in np.argsort(S)[-6:][::-1]]
    return {"quietest_second": q, "level_db": round(20 * np.log10(rms[q] + 1e-12), 1), "dominant": peaks}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--channel", default="mix", choices=["L", "R", "mix"])
    ap.add_argument("--start", type=float, default=0)
    ap.add_argument("--end", type=float, default=None)
    a = ap.parse_args()
    y, sr = sf.read(a.file, always_2d=True)
    y = {"L": y[:, 0], "R": y[:, -1], "mix": y.mean(axis=1)}[a.channel]
    y = y[int(a.start * sr): int(a.end * sr) if a.end else None]
    import json
    print(json.dumps({"file": a.file, **analyse(y, sr), "noise_floor": noise_floor(y, sr)}, indent=1, ensure_ascii=False))

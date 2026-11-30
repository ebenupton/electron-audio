"""The reference the model is scored against, and the score.

reference() is a band-limited rendering of what the player is playing: the
same notes at the same positions (the compiler logs where every channel is in
its original sample in every frame), read from the original samples
interpolated (8 times over, band-limited, then linearly between those),
moving smoothly through each frame, at the tune's volumes, summed, and put
through the same soft clip.  It is not an Amiga: Paula holds each sample
value flat until the next, and this does not.

score() is signal against noise and aliasing: the part of the output that is
coherent with the reference against the part that is not, so that any linear
difference of response is taken out, weighted by the measured speaker and the
ear (weight.py).  It cannot see a wrong pitch or a wrong note: the reference
follows the compiler's own positions.
"""
import numpy as np
from scipy import signal

from song import FS, clipcurve
from weight import weight2


def ideal8(sg, cfg, plog, meta, f0, f1):
    """Frames f0..f1 mixed at 62.5 kHz, about zero, in 6-bit units."""
    T = cfg.T
    out = np.zeros((f1 - f0) * T)
    k = np.arange(T) / T
    up = {}
    for c in range(4):
        nt = meta[f0:f1, c, 0]
        for note in np.unique(nt):
            if note < 0:
                continue
            s, p, v = sg["notes"][note]
            sm = sg["smp"][s]
            if s not in up:
                up[s] = signal.resample_poly(np.concatenate([sm["orig"], np.zeros(16)]), 8, 1, window=("kaiser", 12.0))
            d = up[s]
            idx = np.flatnonzero(nt == note) + f0
            nxt = np.minimum(idx + 1, len(plog) - 1)
            adv = (plog[nxt, c] - plog[idx, c]) / 256.0 / sm["ratio"]
            cont = (meta[nxt, c, 0] == note) & (adv >= 0) & (adv < 64)
            adv = np.where(cont, adv, 0.0)
            # the fetch truncates: on average over a note it reads the sample mean(fraction) of a stored byte late
            # (1/2, unless the step is whole)
            fr = (plog[idx, c] & 255) / 256.0
            seg = np.concatenate([[0], np.cumsum(~cont[:-1] | (np.diff(idx) != 1))])
            mfr = (np.bincount(seg, fr) / np.bincount(seg))[seg]
            pos = (plog[idx, c] / 256.0 - mfr - sm["addr"]) / sm["ratio"]
            pp = (pos[:, None] + adv[:, None] * k[None, :]).reshape(-1)
            if sm["loop"]:
                ls, ll = sm["oloop"]
                pp = np.where(pp >= ls + ll, ls + np.mod(pp - ls, ll), pp)
            pp = pp * 8
            i0 = np.floor(pp).astype(int)
            fr = pp - i0
            ok = (i0 >= 0) & (i0 < len(d) - 1)
            i0 = np.clip(i0, 0, len(d) - 2)
            val = (d[i0] * (1 - fr) + d[i0 + 1] * fr) * ok
            vv = np.array(sg["vols"])[meta[idx, c, 1]] / 64.0          # the volume in force in each frame
            tt = ((idx - f0)[:, None] * T + np.arange(T)[None, :]).reshape(-1)
            out[tt] += val * np.repeat(vv, T) * 31.5 * (128 / 127.0)
    return out


def reference(cp, f0, f1):
    """The reference for frames f0..f1 of a compiled song, 0..1 at 62.5 kHz."""
    return clipcurve(ideal8(cp.sg, cp.C, cp.plog, cp.meta, f0, f1) * cp.C.KV, cp.C)


def ticks(lev):
    """The output at 62.5 kHz (each tick's mean level) for a level a frame: of the frame's two carrier pulses, one
    is cut by 0.7 + level microseconds of its 16 and the other is whole."""
    y = np.zeros(len(lev) * 4)
    y[0::4] = (16 - 0.7 - lev) / 16.0
    y[2::4] = 1.0
    return y


def score(y, x):
    """Output y against reference x: the weighted figure, then unweighted ones for 300-1000, 1000-2000, 2000-3500,
    3500-5000 and 5000-7000 Hz."""
    f, Pxy = signal.csd(x, y, FS, nperseg=4096)
    _, Pxx = signal.welch(x, FS, nperseg=4096)
    _, Pyy = signal.welch(y, FS, nperseg=4096)
    g = np.abs(Pxy) ** 2 / (Pxx * Pyy + 1e-30)
    W = weight2(f) * (f > 50)
    b = []
    for lo, hi in [(300, 1000), (1000, 2000), (2000, 3500), (3500, 5000), (5000, 7000)]:
        m = (f >= lo) & (f < hi)
        b.append("%5.1f" % (10 * np.log10((g * Pyy)[m].sum() / ((1 - g) * Pyy)[m].sum())))
    return "%5.1f dB (%s)" % (10 * np.log10((W * g * Pyy).sum() / (W * (1 - g) * Pyy).sum()), " ".join(b))


def model_score(cp, start, secs):
    """The score of a compiled song's levels over secs seconds from start."""
    T = cp.C.T
    f0 = int(start * FS / T)
    f1 = f0 + int(secs * FS / T)
    return score(ticks(cp.lev[:cp.nf].astype(int))[f0 * T:f1 * T], reference(cp, f0, f1))

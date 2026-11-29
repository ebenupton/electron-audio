#!/usr/bin/env python3
"""A better reference for the tracker's model: lprt.ideal() with the original
samples band-limited-interpolated (8x, then linear between those) instead of
linearly interpolated.  score() gives signal against noise and aliasing with
any linear response difference taken out (coherence)."""
import inspect, os, sys
import numpy as np
from scipy import signal
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lprt
from lprt import FS
from weight import weight2

_up = {}


def up8(d):
    k = id(d)
    if k not in _up:
        _up[k] = signal.resample_poly(np.concatenate([d, np.zeros(16)]), 8, 1, window=("kaiser", 12.0))
    return _up[k]


_src = inspect.getsource(lprt.ideal)
_src = _src.replace("def ideal(", "def ideal8(")
assert 'd = sm["orig"]' in _src and "i0 = np.floor(pp).astype(int)" in _src
_src = _src.replace('d = sm["orig"]', 'd = up8(sm["orig"])')
_src = _src.replace("i0 = np.floor(pp).astype(int)", "pp = pp * 8\n            i0 = np.floor(pp).astype(int)")
exec(_src, dict(lprt.__dict__, up8=up8), globals())


def score(y, x, bands=True):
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


if __name__ == "__main__":
    for T in (8, 5, 4):
        class C(lprt.Cfg):
            pass
        C.T = T
        sg = lprt.song(C)
        pl = lprt.Player(sg, C)
        sums, plog, meta = pl.run()
        f0 = int(40 * FS / T)
        f1 = f0 + int(30 * FS / T)
        u = ideal8(sg, C, plog, meta, f0, f1)
        x = lprt.clipcurve(u, C)
        print("frame %d ticks (%3d cycles): perfect mixer %s | the tracker's mixer %s" % (
            T, 32 * T, score(np.repeat(lprt.clipcurve(u[::T], C), T), x),
            score(np.repeat(lprt.clipcurve(sums[f0:f1] - 128.0, C), T), x)))

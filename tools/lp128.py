#!/usr/bin/env python3
"""LP128: the model of a 128-cycle (15.6 kHz) tracker on the notched carrier.

lprt's song compiler and player model at a frame of 4 ticks, with what the
128-cycle designs change:

  * exact carries (the no-carry stub sets the carry, so every ADC sees C = 1
    and the tables allow for it): lprt's "leak" is off;
  * 256-byte sub-instruments: when a channel's pointer leaves a page, the next
    frame is a HELD frame (no pointer moves, the level is repeated) in which
    the fetch's page is switched;
  * drums stored at the mix rate (in the player's bank);
  * the output: per frame a level j = 0..14, played as carrier trips:
       "full"  both periods cut by 0.7 + j us
       "half"  one period cut by 0.7 + j us, the other by 7.7 us
       "one"   one period cut by 0.7 + j us, the other not cut at all
  * the sum -> level mapping: "table" (any sum, soft clip, as lprt: costs a
    JMP (table)) or "direct" (the sum IS the level: each channel is rounded to
    whole levels and hard-limited so the four cannot leave the 15).

  lp128.py [--secs 30] [--start 40]     quality of each, lpref's coherence score
"""
import argparse, os, sys
import numpy as np
from numba import njit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lprt
from lprt import FS

NL = 15
T = 4
_pend = np.zeros(1, np.int64)
_nhold = np.zeros(1, np.int64)


@njit(cache=True)
def _frames_ph(mem, vol, ptr, step, vt, n, out, o0, plog, leak, pend, nhold):
    """lprt._frames, but a frame after one in which a pointer changed page is a held frame."""
    for i in range(n):
        if pend[0] > 0:
            pend[0] -= 1
            nhold[0] += 1
        else:
            for c in range(4):
                p = ptr[c] + step[c]
                if (p >> 16) != (ptr[c] >> 16):
                    pend[0] += 1
                ptr[c] = p
        s = 0
        for c in range(4):
            plog[o0 + i, c] = ptr[c]
            s += vol[vt[c], mem[ptr[c] >> 8]]
        out[o0 + i] = s


def run(pagehold=True, drum=1.0, aa=0.0, K=0.5):
    """The song through the model.  K: the volume tables' scale against lprt's (0.5: 5-bit values, so that
    twice the sum is a byte: the index of JMP (table)).  Returns (sums, state for the reference, holds a second)."""
    class C(lprt.Cfg):
        pass
    C.T, C.drum, C.aa, C.leak, C.gain, C.KV = T, drum, aa, False, lprt.Cfg.gain / K, K
    sg = lprt.song(C)
    oldv = lprt.voltab
    lprt.voltab = lambda v: np.clip(np.round(32 * K + (np.minimum(np.arange(256), 127) - 64.0) * (31.5 / 63.5) * v / 64.0 * K), 0, int(64 * K) - 1).astype(np.uint8)
    try:
        pl = lprt.Player(sg, C)
    finally:
        lprt.voltab = oldv
    old = lprt._frames
    _pend[0] = 0
    _nhold[0] = 0
    if pagehold:
        lprt._frames = lambda mem, vol, ptr, step, vt, n, out, o0, plog, leak: _frames_ph(mem, vol, ptr, step, vt, n, out, o0, plog, leak, _pend, _nhold)
    try:
        sums, plog, meta = pl.run()
    finally:
        lprt._frames = old
    return sums, (sg, C, plog, meta, pl), _nhold[0] / (len(sums) * T / FS)


def contributions(st):
    """Each channel's sample value x volume in every frame, as a real number
    (-1..1 full scale at volume 64), from the pointer log."""
    sg, C, plog, meta, pl = st
    vols = np.array(sg["vols"])
    v = (pl.mem[plog >> 8].astype(float) - 64.0) / 63.5
    return v * vols[meta[:, :, 1]] / 64.0


def alter(sums, st, mute=(), fixed=None):
    """The sums with channels in mute silent, or (fixed = {channel: volume}) a channel played at one volume
    whatever the song says (a channel with no volume table).  The reference keeps the song as written."""
    sg, C, plog, meta, pl = st
    s = sums.copy()
    mid = int(32 * C.KV)
    for c in mute:
        s -= pl.vol[meta[:, c, 1], pl.mem[plog[:, c] >> 8]].astype(np.int64) - mid
    for c, v in (fixed or {}).items():
        b = pl.mem[plog[:, c] >> 8]
        on = meta[:, c, 1] != pl.vix[0]
        s += np.where(on, pl.vol[pl.vix[v], b].astype(np.int64) - pl.vol[meta[:, c, 1], b].astype(np.int64), 0)
    return s


def levels_table(sums, C):
    xf = lprt.clipcurve(sums - 256.0 * C.KV / 2, C)
    return np.clip(np.round((NL - 1) / 2 - (xf - 0.5) / 0.47 * (NL - 1) / 2), 0, NL - 1).astype(int)


def levels_direct(st, g):
    """The sum is the page of the level's code: channel c contributes round(g x value) levels (g at full
    scale), and sums beyond the 15 levels land on copies of the end levels (a hard clip).  Pages: 8 g + 1."""
    q = np.round(g * contributions(st))
    return np.clip(7 - q.sum(axis=1), 0, NL - 1).astype(int)


def ticks(lv, mode):
    """The output at 62.5 kHz (mean level of each tick) for per-frame levels lv."""
    y = np.zeros(len(lv) * T)
    cut = 0.7 + lv
    y[0::4] = (16 - cut) / 16.0
    if mode == "full":
        y[2::4] = (16 - cut) / 16.0
    elif mode == "half":
        y[2::4] = (16 - 7.7) / 16.0
    else:
        y[2::4] = 1.0
    return y


def score(y, st, start, secs, hard=0.0):
    """hard: the reference is hard-clipped at a channel gain of that many levels (else lprt's soft clip)."""
    import lpref
    lpref._up.clear()                   # (its cache is keyed by id(): stale after another song() has been freed)
    sg, C, plog, meta, pl = st
    f0 = int(start * FS / T)
    f1 = f0 + int(secs * FS / T)
    u = lpref.ideal8(sg, C, plog, meta, f0, f1) * C.KV
    x = np.clip(hard * u / 31.5 / C.KV, -7, 7) if hard else lprt.clipcurve(u, C)
    return lpref.score(y[f0 * T:f1 * T], x)


def current(start, secs):
    import lpref
    lpref._up.clear()
    C = lprt.Cfg
    sg = lprt.song(C)
    pl = lprt.Player(sg, C)
    sums, plog, meta = pl.run()
    xi = lprt.cliptab(C)[sums]
    m = lprt.fsm(xi, C, verbose=False)
    bits, codes = lprt.modulate(m, xi, C)
    f0 = int(start * FS / C.T)
    f1 = f0 + int(secs * FS / C.T)
    x = lprt.clipcurve(lpref.ideal8(sg, C, plog, meta, f0, f1), C)
    return lpref.score(bits[f0 * C.T:f1 * C.T].astype(float), x)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=float, default=30.0)
    ap.add_argument("--start", type=float, default=40.0)
    a = ap.parse_args()
    print("score = signal against noise and aliasing, weighted (300-1k 1-2k 2-3.5k 3.5-5k 5-7k), %g-%g s" % (a.start, a.start + a.secs))
    print("the tracker as it is (256 cycles, 1-bit):            %s" % current(a.start, a.secs))
    for K, ph in ((1.0, False), (1.0, True), (0.5, True)):
        sums, st, hps = run(pagehold=ph, K=K)
        sg, C = st[0], st[1]
        drums = sum(sg["smp"][s]["n"] + sg["smp"][s]["slack"] for s in (2, 4, 5))
        print("128 cycles, %d-bit volume tables, page-switch holds %s (%.0f held frames a second); samples %d bytes (%d of them drums)" % (
            6 if K == 1 else 5, "ON" if ph else "off", hps, len(sg["mem"]), drums))
        lv = levels_table(sums, C)
        print("   mixer alone (sum held, no output stage):          %s" % score(np.repeat(lprt.clipcurve(sums - 128.0 * K, C), T), st, a.start, a.secs))
        for mode in ("full", "half", "one"):
            print("   4 channels, %-4s swing:                           %s" % (mode, score(ticks(lv, mode), st, a.start, a.secs)))
        if K != 0.5:
            continue
        for g in (7, 14):
            lvd = levels_direct(st, g)
            print("   sum = level directly, %2d levels a channel:         %s" % (g, score(ticks(lvd, "one"), st, a.start, a.secs, hard=g)))
        for c in range(4):
            print("   channel %d silent (3 channels), one trip:           %s" % (c, score(ticks(levels_table(alter(sums, st, mute=(c,)), C), "one"), st, a.start, a.secs)))
        for c in (2, 3):
            for v in (64, 48, 32):
                print("   channel %d always at volume %2d (no table), one:     %s" % (c, v, score(ticks(levels_table(alter(sums, st, fixed={c: v}), C), "one"), st, a.start, a.secs)))

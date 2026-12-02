"""The song: the MOD's samples prepared for the player, and its rows.

Each sample is high-passed (below 450 Hz the speaker gives little, and low
frequencies would take most of the range; the bass keeps more, down to
300 Hz, or its tail sinks into the level steps), scaled, and resampled to its
stored rate:

  drums          the mix rate, so a note steps exactly one stored byte a frame
  tonal samples  RHO times their own rate, chosen so that the tune's notes
                 step by nearly whole numbers of 256ths (tune.py)
  the pad        its loop stored as LOOPLEN bytes, which sets its rate

A stored sample here is 7 bits about 64; common.scale() makes the bytes the
player adds.
"""
import os
from fractions import Fraction
import numpy as np
from scipy import signal

from modfile import parse, linearise, PAULA

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
MOD = os.path.join(ROOT, "mods/lost patrol (theme).mod")
FS = 62500.0                 # the ULA's ticks a second
FM = FS / 4                  # the mix rate: a frame is four ticks
BASE = 0x0400                # where the samples are numbered from ("addr" below; the compiler places them)
RHO = {1: 0.9815, 6: 1.0315}             # stored samples per original sample, for the tonal samples
LOOPLEN = {3: 6508}          # the pad's stored loop, bytes
TAIL = 1200                  # frames of a loop's start kept after its end
VOLMERGE = {55: 56, 39: 40, 23: 24}      # volumes played as their neighbours: fewer volume tables
HP = 450.0                   # the high-pass, Hz at a sample's median pitch
HP_OF = {1: 300.0}           # the bass sample's


def resample(x, rho):
    fr = Fraction(rho).limit_denominator(4000)
    return signal.resample_poly(x, fr.numerator, fr.denominator, window=("kaiser", 9.0)), float(fr)


def song():
    """Returns a dict: mem (the stored samples, 7 bits), smp (for each sample: addr, n, loop, ratio, orig: the
    high-passed sample at the MOD's rate and, for a loop, oloop: the loop in the original), notes [(sample,
    period, volume)], rows (in play order: a list of (channel, note index, volume) each; note None is a change of
    volume, -1 a cut), vols (the volumes used)."""
    samples, order, pats = parse(MOD)
    rows, speed = linearise(samples, order, pats)
    periods = {}
    for r in rows:
        for c, s, p, v, vo in r:
            if not vo:
                periods.setdefault(s, set()).add(p)
    # how far into each sample any note gets (original samples)
    need, cur = {}, [None] * 4

    def close(c, t):
        if cur[c]:
            s, p, t0 = cur[c]
            need[s] = max(need.get(s, 0), (t - t0) * PAULA / p)
    for ri, r in enumerate(rows):
        for c, s, p, v, vo in r:
            if not vo:
                close(c, ri * speed * 0.02)
                cur[c] = (s, p, ri * speed * 0.02)
            elif v == 0:
                close(c, ri * speed * 0.02)
                cur[c] = None
    for c in range(4):
        close(c, len(rows) * speed * 0.02)
    maxstep = {s: PAULA / min(ps) / FM for s, ps in periods.items()}
    # the low frequencies taken out of each sample, then all scaled up to the range
    data = {}
    for s in sorted(samples):
        d = samples[s]["data"].astype(float) / 128.0
        loop = samples[s]["loop"]
        if s in periods:
            sos = signal.butter(2, HP_OF.get(s, HP), "high", fs=PAULA / float(np.median(sorted(periods[s]))), output="sos")
            if loop:
                ls, ll = loop
                f = signal.sosfiltfilt(sos, np.concatenate([d[:ls]] + [d[ls:ls + ll]] * 6))
                d = np.concatenate([f[:ls], f[ls + 2 * ll:ls + 3 * ll]])       # (a turn from the middle: it joins itself)
            else:
                d = signal.sosfiltfilt(sos, d)
        data[s] = d
    k = 0.98 / max(np.abs(d).max() for d in data.values())
    data = {s: d * k for s, d in data.items()}
    mem = bytearray()
    smp = {}
    for s in sorted(samples):
        d = data[s]
        loop = samples[s]["loop"]
        if loop:
            ls, ll = loop
            LL = LOOPLEN[s]
            rho = LL / ll
            y, rho2 = resample(np.concatenate([d[:ls]] + [d[ls:ls + ll]] * 4), rho)
            assert abs(rho2 - rho) < 1e-9, (rho, rho2)
            ls2 = int(round(ls * rho))
            y = y[:ls2 + LL + int(TAIL * maxstep[s] * rho) + 8]
            info = {"loop": (ls2, LL), "oloop": (ls, ll)}
        else:
            if s in RHO:
                rho = RHO[s]
            else:
                assert len(periods[s]) == 1, (s, periods[s])
                rho = FM * list(periods[s])[0] / PAULA          # a drum: one stored sample a frame
            y, rho = resample(d, rho)
            y = y[:int(min(len(d), need[s] + 8) * rho) + 1]
            info = {"loop": None}
        q = np.clip(np.round(64 + 63.5 * y), 1, 127).astype(np.uint8)
        info.update(addr=BASE + len(mem), n=len(q), ratio=rho, orig=d)
        mem += q.tobytes()
        smp[s] = info
    vm = lambda v: VOLMERGE.get(v, v)
    notes, vols = [], set()
    ev = []
    nxt_is_note = {}                # (row, channel) of a volume-only event -> the channel's next event is a note
    last = [None] * 4
    for ri, r in enumerate(rows):
        for c, s, p, v, vo in r:
            if last[c] is not None:
                nxt_is_note[last[c]] = not vo
            last[c] = (ri, c) if vo else None
    for ri, r in enumerate(rows):
        e = []
        for c, s, p, v, vo in r:
            v = vm(v)
            if vo and v == 0 and nxt_is_note.get((ri, c), True):
                e.append((c, -1, 0))                # a cut: the note is over
                continue
            vols.add(v)
            if vo:
                e.append((c, None, v))
            else:
                k = (s, p, v)
                if k not in notes:
                    notes.append(k)
                e.append((c, notes.index(k), v))
        ev.append(e)
    return {"mem": bytes(mem), "smp": smp, "notes": notes, "rows": ev, "vols": sorted(vols | {64})}


def step16(sg, s, p):
    """The exact step, in 256ths of a stored byte a frame, of sample s at period p, rounded."""
    return int(round(PAULA / p * sg["smp"][s]["ratio"] / FM * 256))

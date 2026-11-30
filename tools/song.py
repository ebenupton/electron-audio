"""The song: the MOD's samples prepared for the player, and its rows.

song() reads the MOD and returns what the compiler (lpt2.py) and the
reference (lpref.py) work from.  Each sample is high-passed (the Electron's
speaker gives nothing below about 450 Hz, and the bass would take most of the
range), scaled and resampled to the rate it is stored at:

  drums          the mix rate: a note steps exactly one stored byte a frame
  tonal samples  Cfg.rho times their own rate, chosen so that the tune's
                 notes step by nearly whole numbers of 256ths (lptune.py)
  the pad        its loop stored as Cfg.looplen bytes, which sets its rate

A stored sample is 7 bits about 64 here; lpt.scale() makes the bytes the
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


class Cfg:
    T = 4                    # ticks a frame: the mix rate is FS / T
    KV = 0.5                 # a voice's byte is 5 bits, so that twice the sum of four is the index of the JMP (table)
    base = 0x0400            # where the samples are numbered from ("addr" below; not where the player keeps them)
    rho = {1: 0.9815, 6: 1.0315}         # stored samples per original sample, for the tonal samples
    looplen = {3: 6508}      # the pad's stored loop (even; the original is 6634 bytes)
    tail = 1200              # frames of a loop's start kept after its end
    gain = 24.0              # the mix's gain into the soft clip
    amp = 0.47               # the soft clip's peak about 0.5
    volmerge = {55: 56, 39: 40, 23: 24}  # volumes played as their neighbours: fewer volume tables
    hp = 450.0               # the high-pass, in Hz at a sample's usual pitch


def resample(x, rho):
    fr = Fraction(rho).limit_denominator(4000)
    return signal.resample_poly(x, fr.numerator, fr.denominator, window=("kaiser", 9.0)), float(fr)


def song(cfg=Cfg, path=MOD):
    """Returns a dict: mem (the stored samples, 7 bits), smp (for each sample: addr, n, loop, ratio, orig and, for
    a loop, oloop: the loop in the original), notes [(sample, period, volume)], rows (in play order: a list of
    (channel, note index, volume) each; note None is a change of volume, -1 a cut), vols (the volumes used), FM
    (the mix rate)."""
    samples, order, pats = parse(path)
    rows, speed = linearise(samples, order, pats)
    FM = FS / cfg.T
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
    # the bass taken out of each sample, then all scaled up to the range
    data = {}
    for s in sorted(samples):
        d = samples[s]["data"].astype(float) / 128.0
        loop = samples[s]["loop"]
        if s in periods:
            sos = signal.butter(2, cfg.hp, "high", fs=PAULA / float(np.median(sorted(periods[s]))), output="sos")
            if loop:
                ls, ll = loop
                f = signal.sosfiltfilt(sos, np.concatenate([d[:ls]] + [d[ls:ls + ll]] * 6))
                d = np.concatenate([f[:ls], f[ls + 2 * ll:ls + 3 * ll]])       # (a loop from the middle: it joins itself)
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
            LL = cfg.looplen[s]
            rho = LL / ll
            y, rho2 = resample(np.concatenate([d[:ls]] + [d[ls:ls + ll]] * 4), rho)
            assert abs(rho2 - rho) < 1e-9, (rho, rho2)
            ls2 = int(round(ls * rho))
            y = y[:ls2 + LL + int(cfg.tail * maxstep[s] * rho) + 8]
            info = {"loop": (ls2, LL), "oloop": (ls, ll)}
        else:
            if s in cfg.rho:
                rho = cfg.rho[s]
            else:
                assert len(periods[s]) == 1, (s, periods[s])
                rho = FM * list(periods[s])[0] / PAULA          # a drum: one stored sample a frame
            y, rho = resample(d, rho)
            y = y[:int(min(len(d), need[s] + 8) * rho) + 1]
            info = {"loop": None}
        q = np.clip(np.round(64 + 63.5 * y), 1, 127).astype(np.uint8)
        info.update(addr=cfg.base + len(mem), n=len(q), ratio=rho, orig=d)
        mem += q.tobytes()
        smp[s] = info
    vm = lambda v: cfg.volmerge.get(v, v)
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
    return {"mem": bytes(mem), "smp": smp, "notes": notes, "rows": ev, "vols": sorted(vols | {64}), "FM": FM}


def step16(sg, s, p):
    """The exact step, in 256ths of a stored byte a frame, of sample s at period p, rounded."""
    return int(round(PAULA / p * sg["smp"][s]["ratio"] / sg["FM"] * 256))


def clipcurve(u, cfg=Cfg):
    """The mix (the sum of the four voices about zero, in 6-bit units) -> the output, 0..1: a soft clip."""
    return 0.5 + cfg.amp * np.tanh(cfg.gain * u / 126.0)

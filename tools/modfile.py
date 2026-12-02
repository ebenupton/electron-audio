"""Reads the MOD: its samples, and its rows in play order.

A 15-sample Soundtracker file.  Understood: notes, sample numbers, set volume
(C), set speed (F) and position jump (B), which is all the tune uses.
"""
import numpy as np

PAULA = 3546895.0            # the PAL Amiga's clock: a note of period p plays its sample at PAULA / p Hz
NS = 15
ORDER = 20 + 30 * NS         # the song's length, a spare byte, 128 positions; then the patterns


def parse(path):
    """({sample: data, vol, loop (start, length in bytes) or None}, the order, the patterns: 64 rows of four
    (sample, period, command, parameter))."""
    d = open(path, "rb").read()
    order = list(d[ORDER + 2:ORDER + 2 + d[ORDER]])
    npat = max(d[ORDER + 2:ORDER + 130]) + 1
    pat0 = ORDER + 130
    samples = {}
    off = pat0 + npat * 1024
    for i in range(NS):
        h = d[20 + 30 * i:50 + 30 * i]
        ln = (h[22] << 8 | h[23]) * 2
        rs, rl = h[26] << 8 | h[27], (h[28] << 8 | h[29]) * 2
        if ln:
            samples[i + 1] = {"data": np.frombuffer(d[off:off + ln], np.int8).astype(np.int16), "vol": h[25], "loop": (rs, rl) if rl > 2 else None}
        off += ln
    pats = []
    for p in range(npat):
        rows = []
        for r in range(64):
            cells = []
            for c in range(4):
                b = d[pat0 + p * 1024 + r * 16 + c * 4:pat0 + p * 1024 + r * 16 + c * 4 + 4]
                cells.append(((b[0] & 0xF0) | (b[2] >> 4), ((b[0] & 15) << 8) | b[1], b[2] & 15, b[3]))
            rows.append(cells)
        pats.append(rows)
    return samples, order, pats


def linearise(samples, order, pats):
    """(the rows in play order, each a list of (channel, sample, period, volume, volume only); the speed in
    ticks a row).  The tune ends at a jump back."""
    speed = 6
    out = []
    cur = [0, 0, 0, 0]
    pos = 0
    seen = set()
    while pos < len(order) and pos not in seen:
        seen.add(pos)
        jump = None
        for r in range(64):
            ev = []
            for c, (smp, per, cmd, par) in enumerate(pats[order[pos]][r]):
                if cmd == 15 and 0 < par < 32:
                    speed = par
                if smp:
                    cur[c] = smp
                vol = min(par, 64) if cmd == 12 else None
                if per and cur[c] in samples:
                    ev.append((c, cur[c], per, vol if vol is not None else samples[cur[c]]["vol"], False))
                elif vol is not None:
                    ev.append((c, 0, 0, vol, True))
                if cmd == 11:
                    jump = par
            out.append(ev)
            if jump is not None:
                break
        pos = pos + 1 if jump is None or jump <= pos else jump
    return out, speed

#!/usr/bin/env python3
"""LPTUNE: which stored rates would put the tune's notes nearest to whole steps.

A voice steps a whole number of 256ths of a stored byte each frame, so a note
is in tune only as far as its ideal step, raised to make up for the held
frames in its life, is near a whole number.  From one run of lpt3's compiler
this prints, for each tonal sample, the pitch error as built and the
multipliers of its stored rate that would give the least error with the held
frames as they are now (rms and worst, in cents, weighted by each note's
length and volume), with what each would cost in bytes.

A multiplier near 1.00000 at the head of a sample's list means there is
nothing to gain.  Otherwise put the new rate in lpt.py (RHO, or LOOP for the
pad, whose rate is set by its stored loop's length), run the pitch-map passes
again (see the README) and then this again: changing a rate moves the page
steps, and so the held frames.

  lptune.py
"""
import collections, os, sys
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lpt3, lpt


def main():
    os.makedirs(lpt3.OUT, exist_ok=True)
    pl = lpt3.Player()
    code, sym = lpt3.assemble(pl, lpt.trim("lpt3"))
    cp = lpt3.Compiler(pl, sym)             # (the stored bytes' values do not matter here: the computed ones)
    pm, line = cp.pitchmap()
    print(line)
    print("free: main RAM %d bytes, the mixer's bank %d" % (cp.free_main, 0xC000 - cp.sym["SMPB"] - cp.used2))
    by = collections.defaultdict(list)
    for (r, ch, s, st, ex, h, n, vol, e, fs) in cp.perr:
        if s in lpt.DRUMS or st >= 256 or vol == 0:
            continue
        by[s].append((ex / (1 - h), n * vol, e))
    for s, L in sorted(by.items()):
        x, w, e0 = (np.array([t[i] for t in L], float) for i in range(3))
        size, res = cp.sg["smp"][s]["n"], []
        for m in np.arange(0.955, 1.0451, 0.00025):
            y = x * m
            if y.max() > 255.4:
                continue
            e = 1200 * np.log2(np.round(y) / y)
            res.append((np.sqrt(np.average(e ** 2, weights=w)), np.abs(e).max(), m))
        res.sort()
        print("sample %d (stored at %.5f of its rate, %d bytes): rms %.1f cents as built; best multipliers: %s" % (
            s, cp.sg["smp"][s]["ratio"], size, np.sqrt(np.average(e0 ** 2, weights=w)),
            ", ".join("%.5f rms %.1f worst %.1f (%+d bytes)" % (m, a, b, size * (m - 1)) for a, b, m in res[:8])))


if __name__ == "__main__":
    main()

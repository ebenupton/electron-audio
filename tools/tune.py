#!/usr/bin/env python3
"""Which stored rates would put the tune's notes nearest to whole steps.

For a tune whose stored rates are given (tunes.py, prep: fixed), which is
Lost Patrol; Woodland's rates are set by its samples' highest notes.

A voice steps a whole number of 256ths of a stored byte each frame, so a note
is in tune only as far as its ideal step, raised to make up for the held
frames in its life, is near a whole number.  For each tonal sample this
prints the pitch error as built and the multipliers of its stored rate that
would give the least error with the held frames as they are (rms and worst,
in cents, weighted by each note's length and volume), with their cost in
bytes.

A multiplier of 1.00000 at the head of a list means there is nothing to
gain.  A changed rate goes in tunes.py (rho, or looplen for the pad); it
moves the page steps, and so the held frames: measure the pitch map again
(lpt3.py --pmap) and run this again.

  tune.py [--tune NAME]
"""
import argparse, collections
import numpy as np

import sys

import tunes
import lpt3, common


def main():
    ap = argparse.ArgumentParser(description="Which stored rates would put the tune's notes nearest to whole steps (see the top of this file).")
    tunes.argument(ap)
    ap.parse_args()
    if tunes.CFG["prep"] != "fixed":
        sys.exit("tune.py is for a tune whose stored rates are given (prep: fixed); this tune's are set by its highest notes")
    pl, sym, cp = lpt3.compile_song()
    print(cp.pitchmap()[1])
    print("free: main RAM %d bytes, the mixer's bank %d" % (cp.free_main, 0xC000 - sym["SMPB"] - len(cp.bmem)))
    by = collections.defaultdict(list)
    for (r, ch, s, st, ex, h, n, vol, e) in cp.perr:
        if s in common.DRUMS or st >= 256 or vol == 0:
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

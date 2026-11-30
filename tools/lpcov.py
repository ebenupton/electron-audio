#!/usr/bin/env python3
"""How much of each stored sample the tune reads.

From one run of the compiler with its read log, this prints for every stored
sample (and the pad's two copies) where it is, how many of its bytes are ever
read, the last offset read and the number of reads.  A sample whose last read
offset is well short of its length has a tail that can be cut:
data/lpt3-used.json holds {sample: bytes to keep} for the samples in main
RAM, and the compiler stores no more than that.

  lpcov.py            the build as it is
  lpcov.py --whole    with every sample whole, which is how to measure them
                      afresh (they then fit only without the pad's fade-in
                      copy, so that is left out and its note is not played)
"""
import sys
import numpy as np

import lpt3, lpt


def main():
    whole = "--whole" in sys.argv[1:]
    pl, sym, cp = lpt3.compile_song(log=True, whole=whole)      # (which bytes are read does not depend on their values: the computed ones)
    used = np.zeros(65536, np.int64)
    for v in range(4):
        used += np.bincount(cp.alog[:cp.nf, v], minlength=65536)
    items = [("copy", cp.copy)] + ([] if whole else [("fade", cp.copyb)])
    items += [("main %d" % s, i) for s, i in cp.info.items()] + [("bank %d" % s, i) for s, i in cp.binfo.items()]
    for nm, i in sorted(items, key=lambda x: x[1]["base"]):
        u = used[i["base"]:i["base"] + i["n"]]
        r = np.flatnonzero(u > 0)
        print("%-7s at &%04X, %5d bytes, loop %s: %5d read (%.0f%%), last read offset %s, %d reads" % (
            nm, i["base"], i["n"], i.get("loop"), (u > 0).sum(), 100 * (u > 0).mean(), r.max() if len(r) else None, u.sum()))
    print("notes:", {k: v for k, v in cp.stats.items() if k in ("copy", "fade", "muted", "loud", "silent", "wrap")})
    print("free: main RAM %d bytes, the mixer's bank %d; reads of the silent page (&%04X): %d" % (
        cp.free_main, 0xC000 - sym["SMPB"] - len(cp.bmem), lpt.SIL, used[lpt.SIL:lpt.SIL + 256].sum()))


if __name__ == "__main__":
    main()

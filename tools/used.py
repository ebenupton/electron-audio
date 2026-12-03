#!/usr/bin/env python3
"""How much of each stored sample the tune reads.

Prints, for every stored sample (and, in Lost Patrol, the pad's two copies):
where it is, how many of its bytes are read, the last offset read and the
number of reads.

  used.py                    the build as it is
  used.py --whole            every sample whole, to measure afresh.  Lost
                             Patrol's samples then fit only without the
                             pad's fade-in copy, so its note is not played
  used.py --whole --check    fail if the tune reads past a length it keeps

The lengths kept are keep in tunes.py: {sample: bytes to store} for the
one-shot samples in main RAM whose rates and lengths are given (prep:
fixed).  The compiler stores no more of them.  A tune prepared by
song.auto() has no keep: its lengths come from the notes themselves.

The tune is --tune NAME (default: $TUNE, else lost-patrol).
"""
import argparse
import numpy as np

import sys

import tunes
from tunes import CFG
import lpt3, common


def main():
    ap = argparse.ArgumentParser(description="How much of each stored sample the tune reads (see the top of this file).")
    tunes.argument(ap)
    ap.add_argument("--whole", action="store_true", help="every sample whole and no fade-in copy: measure afresh")
    ap.add_argument("--check", action="store_true", help="with --whole: fail if the tune reads past a length it keeps (tunes.py: keep)")
    a = ap.parse_args()
    whole = a.whole
    pl, sym, cp = lpt3.compile_song(log=True, whole=whole, computed=True)       # (what is read does not depend on the bytes' values)
    used = np.zeros(65536, np.int64)
    for v in range(4):
        used += np.bincount(cp.alog[:cp.nf, v], minlength=65536)
    items = ([("copy", cp.copy)] + ([] if whole else [("fade", cp.copyb)])) if CFG["copies"] else []
    name = lambda s, d: "%s %d" % s if isinstance(s, tuple) else "%s %d" % (d, s)
    items += [(name(s, "main"), i) for s, i in cp.info.items()] + [(name(s, "bank"), i) for s, i in cp.binfo.items()]
    last = {}
    for nm, i in sorted(items, key=lambda x: x[1]["base"]):
        u = used[i["base"]:i["base"] + i["n"]]
        r = np.flatnonzero(u > 0)
        last[nm] = int(r.max()) if len(r) else -1
        print("%-7s at &%04X, %5d bytes, loop %s: %5d read (%.0f%%), last read offset %s, %d reads" % (
            nm, i["base"], i["n"], i.get("loop"), (u > 0).sum(), 100 * (u > 0).mean(), r.max() if len(r) else None, u.sum()))
    print("notes:", {k: v for k, v in cp.stats.items() if k in ("copy", "fade", "muted", "loud", "silent", "wrap")})
    print("free: main RAM %d bytes, the mixer's bank %d; reads of the silent page (&%04X): %d" % (
        cp.free_main, 0xC000 - sym["SMPB"] - len(cp.bmem), common.SIL, used[common.SIL:common.SIL + 256].sum()))

    if a.check:
        keep = CFG.get("keep", {})
        print("lengths kept: %s" % ("; ".join("sample %d read to offset %d of the %d kept" % (s, last["main %d" % s], n) for s, n in keep.items()) or "none"))
        if not whole:
            sys.exit("--check goes with --whole")
        bad = [s for s, n in keep.items() if last["main %d" % s] >= n]
        if bad:
            sys.exit("the tune reads past the kept length of sample %s" % bad)


if __name__ == "__main__":
    main()

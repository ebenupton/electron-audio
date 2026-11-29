#!/usr/bin/env python3
"""LPCOV: how much of each stored sample the tune reads.

From one run of lpt3's compiler with its read log, this prints for every
stored sample (and the pad's two copies) where it is, how many of its bytes
are ever read, the last offset read and the number of reads.  A sample whose
last read offset is well short of its length has a tail that can be cut:
data/lpt3-used.json holds {sample: bytes to keep} for the samples in main
RAM, and lpt3.py stores no more than that (LPT_TRIM=none builds with every
sample whole, which is how to measure them afresh).

  lpcov.py
"""
import os, sys
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lpt3, lpt


def main():
    os.makedirs(lpt3.OUT, exist_ok=True)
    lpt3.LOG = True
    pl = lpt3.Player()
    code, sym = lpt3.assemble(pl, lpt.trim("lpt3"))
    cp = lpt3.Compiler(pl, sym)             # (which bytes are read does not depend on their values: the computed ones)
    used = np.zeros(65536, np.int64)
    for v in range(4):
        used += np.bincount(cp.alog[:cp.nf, v], minlength=65536)
    items = [("copy", cp.copy)] + ([("fade", cp.copyb)] if lpt3.FADER else [])
    items += [("main %d" % s, i) for s, i in cp.info.items()] + [("bank %d" % s, i) for s, i in cp.binfo.items()]
    for nm, i in sorted(items, key=lambda x: x[1]["base"]):
        u = used[i["base"]:i["base"] + i["n"]]
        r = np.flatnonzero(u > 0)
        print("%-7s at &%04X, %5d bytes, loop %s: %5d read (%.0f%%), last read offset %s, %d reads" % (
            nm, i["base"], i["n"], i.get("loop"), (u > 0).sum(), 100 * (u > 0).mean(), r.max() if len(r) else None, u.sum()))
    print("notes:", {k: v for k, v in cp.stats.items() if k in ("copy", "fade", "muted", "loud", "silent", "wrap")})
    print("free: main RAM %d bytes, the mixer's bank %d; reads of the silent page (&%04X): %d" % (
        cp.free_main, 0xC000 - cp.sym["SMPB"] - cp.used2, lpt3.SIL, used[lpt3.SIL:lpt3.SIL + 256].sum()))


if __name__ == "__main__":
    main()

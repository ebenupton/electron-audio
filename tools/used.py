#!/usr/bin/env python3
"""How much of each stored sample the tune reads.

Prints, for every stored sample and the pad's two copies: where it is, how
many of its bytes are read, the last offset read and the number of reads.
data/used.json holds {sample: bytes to store} for the one-shot samples in
main RAM; the compiler stores no more.

  used.py            the build as it is
  used.py --whole    every sample whole, to measure afresh (they then fit
                     only without the pad's fade-in copy, so its note is not
                     played)
"""
import argparse
import numpy as np

import lpt3, common


def main():
    ap = argparse.ArgumentParser(description="How much of each stored sample the tune reads (see the top of this file).")
    ap.add_argument("--whole", action="store_true", help="every sample whole and no fade-in copy: measure afresh")
    whole = ap.parse_args().whole
    pl, sym, cp = lpt3.compile_song(log=True, whole=whole, computed=True)       # (what is read does not depend on the bytes' values)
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
        cp.free_main, 0xC000 - sym["SMPB"] - len(cp.bmem), common.SIL, used[common.SIL:common.SIL + 256].sum()))


if __name__ == "__main__":
    main()

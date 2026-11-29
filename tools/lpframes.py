#!/usr/bin/env python3
"""The tracker's two frames: lp128gen's exhaustive search, run with the flags
each wants, and the result written to data/frames.  The files are shipped;
this is how they were made (well under a minute each).

  frame-x23b.json   the ordinary frame: four variable-rate voices, volume
                    tables on voices 2 and 3, voice 1 fetched from the
                    mixer's bank
  frame-drum.json   drum mode: voice 2 steps one sample a frame (LP128_FIXV=2),
                    tables on voices 0, 2 and 3

Both are searched with the frame counter in X (LP128_XCNT=1, LP128_X0=3), a
cell voice's step in a cell too (LP128_STCELL=1), a fraction's store allowed
in the variants (LP128_PBFREE=1), and a write allowed between DEX and BEQ and
between a cell voice's LDA and ADC (LP128_SPLITCNT=1, LP128_SPLITPA=1).

A frame is: tc and te (the cycles at which the common block starts and
ends), the common block's items in order (W = a write to &FE07), each
level's variant, and which voices keep their fraction in a memory cell.

  lpframes.py [x23b] [drum] [--out DIR]
"""
import argparse, json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
X = dict(LP128_XCNT="1", LP128_X0="3", LP128_STCELL="1", LP128_M192="0", LP128_PBFREE="1", LP128_SPLITCNT="1", LP128_SPLITPA="1")
# name: (environment, cv()'s arguments, the sets of cell voices to try in order)
FRAMES = {
    "x23b": (X, dict(trips=("v", None), jp=5, fast=(1,), tables=(2, 3)), [(3,), (2, 3), (0, 2, 3)]),
    "drum": (dict(X, LP128_FIXV="2"), dict(trips=("v", None), jp=5, fast=(1,), tables=(0, 2, 3)), [(3,), (0, 3), (0, 1, 3)]),
}


def search(name):
    """(Run in a process of its own: lp128gen reads its flags when imported.)"""
    env, kw, cellsets = FRAMES[name]
    os.environ.update(env)
    sys.path.insert(0, HERE)
    import lp128gen as G
    nm = lambda o: [i if i == "W" else i.name for i in o]
    for cells in cellsets:
        r = G.cv(cells=cells, **kw)
        if r:
            var = {str(j): nm(o) for j, o in r[3].items()}
            return dict(tc=r[0], te=r[2], common=nm(r[1]), var=var, cells=list(cells), tables=list(kw["tables"]))
    return None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*", help="of %s (default: all)" % ", ".join(FRAMES))
    ap.add_argument("--out", default=os.path.join(HERE, "..", "data", "frames"))
    ap.add_argument("--one", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.one:
        fr = search(a.one)
        if fr is None:
            sys.exit("%s: no fit" % a.one)
        json.dump(fr, open(os.path.join(a.out, "frame-%s.json" % a.one), "w"))
        print("frame-%s.json: common block %d..%d" % (a.one, fr["tc"], fr["te"]), flush=True)
    else:
        os.makedirs(a.out, exist_ok=True)
        ps = [subprocess.Popen([sys.executable, os.path.abspath(__file__), "--one", n, "--out", a.out]) for n in (a.names or FRAMES)]
        sys.exit(max(p.wait() for p in ps))

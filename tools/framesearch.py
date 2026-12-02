#!/usr/bin/env python3
"""The frame search: how four voices and one trip fit 128 cycles.

A cycle-exact scheduler for the frame: straight-line code, the two writes to
&FE07 each at its exact cycle, and every slow access (main RAM, &FExx)
waiting for its clock phase and then taking two cycles.

Time is in 2 MHz cycles, numbered as the emulator stamps them (mod 128): the
write that begins the trip has its slow cycle at 21, the write that ends it
at 33 + 2 j for level j.  A write instruction is three fast cycles and the
slow one, so it starts three cycles before (or four, wasting one).

The frame's work is a set of ITEMS, each a run of instructions that no write
may split, with the rules that keep A, the carry and Y meaningful (class
Sem).  The frame is one COMMON block (a single copy: everything whose
operands are state) followed by one VARIANT for each level (code with no
state of its own: it works on fixed addresses).  The common block ends with
the JMP (table) that picks the variant; a variant ends with a JMP back.

cv() searches every order of the items, exhaustively, for a common block and
fifteen variants that take exactly 128 cycles.  lpt3.py reads the results
from data/frames and turns them into code; run by itself this file makes
those two files again:

  ordinary.json   the ordinary frame: four variable-rate voices, volume
                  tables on voices 2 and 3
  drum.json       the drum frame: voice 2 steps one sample a frame, tables
                  on voices 0, 2 and 3

Both have voice 1 fetched from the mixer's own bank (a fast fetch).  A file
holds tc and te (the cycles at which the common block starts and ends), the
common block's items in order (W: a write to &FE07), each level's variant,
and which voices keep their fraction and step in memory cells.

  framesearch.py [--out DIR]
"""
import argparse, json, os

F = 128                         # cycles a frame
OFFW, ONW = 21, 33              # the slow cycles of the two writes (the second for level 0)
NL = 15


def cost(cyc, t):
    """Time after running cycle string cyc from t.  S = a slow cycle (odd stamps)."""
    for ch in cyc:
        if ch == "S":
            if not (t & 1):
                t += 1
            t += 2
        else:
            t += 1
    return t


# ------------------------------------------------------------------ items
class Item:
    def __init__(self, name, cyc, asm, common=False, **kw):
        self.name, self.cyc, self.asm, self.common = name, cyc, asm, common
        self.__dict__.update(kw)


def items(tables, cells=False, fast=(), fix=None):
    """The frame's work.  Voices in tables go through a volume table; those in fast are fetched from sideways
    RAM; voice fix steps exactly one sample a frame.  cells: fractions and steps in memory cells (an LDA and an
    ADC that a write may come between, and no state in the code) instead of operands (common block only)."""
    L = []
    for c in range(4):
        if c == fix:
            L.append(Item("p%dc" % c, "FFFFFF", ["INC f%d + 1" % c], kind="inc", c=c))
            continue
        if cells:
            L.append(Item("p%dl" % c, "FFFF", ["LDA frc%d" % c], kind="pa1", c=c))
            L.append(Item("p%da" % c, "FFFF", ["ADC stc%d" % c], kind="pa2", c=c))
        else:
            L.append(Item("p%da" % c, "FFFF", [".fr%d LDA #0" % c, ".st%d ADC #0" % c], True, kind="pa", c=c))
        L.append(Item("p%db" % c, "FFFF", ["STA fraction"], kind="pb", c=c))      # (stateless: it may sit in a variant)
        L.append(Item("p%dc" % c, "FFFFFFFF", ["BCC nc%d" % c, "INC f%d + 1" % c], kind="pc", c=c))
    st = 0
    for c in range(4):
        S = "FFFF" if c in fast else "FFFS"
        if c in tables:
            L.append(Item("f%d" % c, S, [".f%d LDY SIL" % c], True, kind="sum", stage=st, xd=True)); st += 1
            L.append(Item("v%d" % c, "FFFF", [".v%d ADC VOL, Y" % c], True, kind="sum", stage=st)); st += 1
        else:
            L.append(Item("f%d" % c, S, [".f%d %s SIL" % (c, "LDA" if c == 0 else "ADC")], True, kind="sum", stage=st)); st += 1
    L.append(Item("sta", "FFFF", ["STA jv + 1"], kind="sum", stage=st))
    L.append(Item("dex", "FF", ["DEX"], kind="cnta"))             # the frame counter: only a write may come between these two
    L.append(Item("beq", "FF", ["BEQ event"], kind="cntb"))
    L.append(Item("ldx", "FF", ["LDY #OFF"], kind="ldx"))
    L.append(Item("ldon", "FF", ["LDY #ON"], kind="ldon"))
    return L


class Sem:
    """What must hold for the code to mean what it says: (A's owner, the voice whose carry is pending, the sum's
    stage, what Y holds: 0 the value that begins a trip, 1 nothing, 2 a fetched byte not yet used, 3 the value
    that ends a trip)."""
    START = ("free", -1, 0, 3)

    @staticmethod
    def step(s, it, nstage):
        a, cy, st, xd = s
        k = it.kind
        if k == "pa":
            if a != "free" or cy != -1 or (0 < st < nstage):
                return None
            return ("p%d" % it.c, it.c, st, xd)
        if k == "pa1":
            if a != "free" or (0 < st < nstage):
                return None
            return ("l%d" % it.c, cy, st, xd)
        if k == "pa2":
            return ("p%d" % it.c, it.c, st, xd) if a == "l%d" % it.c and cy == -1 else None
        if k == "pb":
            return ("free", cy, st, xd) if a == "p%d" % it.c else None
        if k == "pc":
            return (a, -1, st, xd) if cy == it.c else None
        if k == "sum":
            if it.stage != st:
                return None
            if st == 0 and a != "free":
                return None
            if st >= 1 and cy != -1 and "ADC" in it.asm[0]:
                return None                     # an ADC of the sum with a pointer's carry still to be used
            if "STA" in it.asm[0]:
                return ("free", cy, 0, 1 if xd == 2 else xd)
            if getattr(it, "xd", False) and xd == 2:
                return None
            return ("sum", cy, st + 1, 2 if getattr(it, "xd", False) else (1 if xd == 2 else xd))
        if k == "ldx":
            return (a, cy, st, 0) if xd != 2 else None
        if k == "ldon":
            return (a, cy, st, 3) if xd != 2 else None
        return s

    @staticmethod
    def write_ok(s, kind):
        return s[3] == (0 if kind == "off" else 3)


def writes(j, t0, t1):
    """The writes of level j with their slow cycle in [t0, t1): (cycle, "off" or "on")."""
    out = []
    for base in range(-F, 3 * F, F):
        out.append((base + OFFW, "off"))
        out.append((base + ONW + 2 * j, "on"))
    return sorted(w for w in out if t0 <= w[0] < t1)


# ------------------------------------------------------------------ the search
class Block:
    """Sequence a set of items from t0, with the pinned writes ws, to finish (after the 3-cycle JMP) exactly at
    t1.  Returns the order (items and "W") or None."""

    def __init__(self, its, ws, t0, t1, sem0, nstage):
        self.its, self.ws, self.t0, self.t1, self.sem0, self.nstage = its, ws, t0, t1, sem0, nstage
        self.ka = next(k for k, o in enumerate(its) if o.kind == "cnta")
        self.kb = next(k for k, o in enumerate(its) if o.kind == "cntb")

    def solve(self):
        self.seen = set()
        return self._go(0, 0, self.t0, self.sem0)

    def _go(self, mask, wi, t, s):
        key = (mask, wi, t, s)
        if key in self.seen:
            return None
        self.seen.add(key)
        n = len(self.its)
        wnext = self.ws[wi][0] if wi < len(self.ws) else None
        if mask == (1 << n) - 1 and wnext is None:
            gap = self.t1 - 3 - t
            if gap >= 0 and gap != 1 and s == Sem.START:
                return []
            return None
        lim = (wnext - 3) if wnext is not None else self.t1 - 3
        if t > lim:
            return None
        ka, kb = self.ka, self.kb
        for i in range(n):
            if mask >> i & 1:
                continue
            it = self.its[i]
            if it.kind == "cntb" and not mask >> ka & 1:
                continue
            if it.kind != "cntb" and (mask >> ka & 1) and not (mask >> kb & 1):
                continue
            if it.kind == "pa" and any(o.kind == "pa" and o.c < it.c and not mask >> k & 1 for k, o in enumerate(self.its)):
                continue
            s2 = Sem.step(s, it, self.nstage)
            if s2 is None:
                continue
            t2 = cost(it.cyc, t)
            if t2 > lim:
                continue
            r = self._go(mask | 1 << i, wi, t2, s2)
            if r is not None:
                return [it] + r
        if wnext is not None:
            if not Sem.write_ok(s, self.ws[wi][1]):
                return None
            r = self._go(mask, wi + 1, wnext + 2, s)
            if r is not None:
                return ["W"] + r
        return None


def cv(tables, cells, fast=(), fix=None, jp=5):
    """The first common block and variants that fit.  cells: the voices whose fraction and step live in memory
    cells.  jp: the cycles of the jump that ends the common block.  Returns (tc, the common block's order, te,
    {level: its variant's order}) or None."""
    its = []
    for c in range(4):
        its += [i for i in items(tables, cells=(c in cells), fast=fast, fix=fix)
                if i.kind in ("pa", "pa1", "pa2", "pb", "pc") and i.c == c]
    its += [i for i in items(tables, fast=fast, fix=fix) if i.kind not in ("pa", "pa1", "pa2", "pb", "pc")]
    sums = [i for i in its if i.kind == "sum"]
    nst = len(sums) - 1
    if max(tables) == 3:
        sums[-2].common = False                 # (the last voice's table fetch need not be in the common block)
    n = len(its)
    fixed = lambda t0, t1: [w for w in writes(0, t0, t1) if w in writes(NL - 1, t0, t1)]
    var_at = lambda t0, t1: [w for j in range(NL) for w in writes(j, t0, t1) if w not in fixed(t0, t1)]
    for tc in range(0, F):
        if var_at(tc - 4, tc + 3):
            continue
        # ---- every common block that starts at tc: a search over (items done, writes done, time, Sem); the jump
        # may end it anywhere
        ws = fixed(tc, tc + F)
        seen = {}
        stack = [(0, 0, tc, Sem.START, ())]
        ends = {}
        while stack:
            mask, wi, t, s, path = stack.pop()
            key = (mask, wi, t, s)
            if key in seen:
                continue
            seen[key] = 1
            wnext = ws[wi][0] if wi < len(ws) else None
            # end the block here?  (nothing that varies with the level may fall within the jump)
            if mask and all((mask >> i & 1) or not its[i].common for i in range(n)):
                if (wnext is None or t + jp <= wnext - 3) and not var_at(tc - 4, t + jp + 3):
                    ends.setdefault((mask, t, s), path)
            lim = (wnext - 3) if wnext is not None else tc + F
            for i in range(n):
                if mask >> i & 1:
                    continue
                if its[i].kind == "pa" and any(o.kind == "pa" and o.c < its[i].c and not mask >> k & 1 for k, o in enumerate(its)):
                    continue
                if its[i].kind in ("cnta", "cntb"):
                    continue                    # (the counter stays in the variants)
                s2 = Sem.step(s, its[i], nst)
                if s2 is None:
                    continue
                t2 = cost(its[i].cyc, t)
                if t2 <= lim:
                    stack.append((mask | 1 << i, wi, t2, s2, path + (i,)))
            if wnext is not None and t <= lim and Sem.write_ok(s, ws[wi][1]) and wnext + 2 - tc < F - 8:
                stack.append((mask, wi + 1, wnext + 2, s, path + ("W",)))
        # ---- the variants for each
        for (mask, t, s), path in sorted(ends.items(), key=lambda e: -bin(e[0][0]).count("1")):
            te = t + jp
            vits = [its[i] for i in range(n) if not mask >> i & 1]
            res = {}
            for j in sorted(range(NL), key=lambda q: -abs(q - 7)):
                r = Block(vits, writes(j, te - 3, tc + F - 3), te, tc + F, s, nst).solve()
                if r is None:
                    break
                res[j] = r
            else:
                return tc, [its[i] if i != "W" else "W" for i in path], te, res
    return None


# name: (cv()'s arguments, the sets of cell voices to try in order)
FRAMES = {
    "ordinary": (dict(fast=(1,), tables=(2, 3)), [(3,), (2, 3), (0, 2, 3)]),
    "drum": (dict(fast=(1,), tables=(0, 2, 3), fix=2), [(3,), (0, 3), (0, 1, 3)]),
}


def search(name):
    kw, cellsets = FRAMES[name]
    nm = lambda o: [i if i == "W" else i.name for i in o]
    for cells in cellsets:
        r = cv(cells=cells, **kw)
        if r:
            return dict(tc=r[0], te=r[2], common=nm(r[1]), var={str(j): nm(o) for j, o in r[3].items()}, cells=list(cells), tables=list(kw["tables"]))
    return None


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Searches for the two frames and writes them as JSON (see the top of this file).")
    ap.add_argument("--out", help="where to write them (default data/frames)", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "frames"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    for name in FRAMES:
        fr = search(name)
        if fr is None:
            raise SystemExit("%s: no fit" % name)
        json.dump(fr, open(os.path.join(a.out, "%s.json" % name), "w"))
        print("%s.json: common block %d..%d" % (name, fr["tc"], fr["te"]), flush=True)

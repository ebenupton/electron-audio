#!/usr/bin/env python3
"""LP128: does a 4-channel tracker frame fit 128 cycles on the notched carrier?

A cycle-exact scheduler for the frame, on the first tracker's principles: straight
line code, every &FE07 write at its exact cycle, a slow access (main RAM,
&FExx) waiting for its clock phase and then taking two cycles.

Time is in 2 MHz cycles, numbered as clkh stamps them (mod 128): the off-write
of period p has its slow cycle at 21 + 64 p, the on-write of level j at
33 + 2 j + 64 p (phases proven on the machine by an earlier stored-stream player).  A write instruction is three fast
cycles and the slow one, so it starts at W - 3 (or W - 4, wasting one).

Work is a set of ITEMS, each a run of instructions that no write may split,
with the rules that keep A, the carry and X meaningful (class Sem).  Two
architectures:

  paper   one whole copy of the frame per level, state in instruction
          operands, as first sketched.  NOT SOUND (a copy cannot see the
          operands another copy wrote); costed only to show the paper count.
  cv      one COMMON block (a single copy: everything whose operands are
          state) and one VARIANT block per level (only code with no state of
          its own: it works on fixed addresses in the common block).  Common
          -> variant is the level dispatch (a JMP whose high byte the sum
          patches); variant -> common is a plain JMP.

  lp128gen.py            the survey: what fits, what does not, by how much
"""
import itertools, os, sys
from functools import lru_cache

PERIOD = 64
OFFW = int(os.environ.get("LP128_OFFW", 21))      # 21 or 23: both proven on the machine by earlier stored-stream players
ONW = 33
NL = 15
M192 = int(os.environ.get("LP128_M192", 0))     # 1: the items of a 192-cycle frame (steps of any size: fraction and step in cells, the low byte added to, not INCed; the counter first)
XCNT = int(os.environ.get("LP128_XCNT", 0))
SPLITCNT = int(os.environ.get("LP128_SPLITCNT", 0))  # 1 (with XCNT): DEX and BEQ are two items; only a write may come between them
SPLITPA = int(os.environ.get("LP128_SPLITPA", 0))  # 1: a cell voice's LDA frc / ADC stc are two items (a write may come between)
PBFREE = int(os.environ.get("LP128_PBFREE", 0))   # 1: a fraction's store (stateless: it writes the common block's operand) may sit in the variants
FIXV = int(os.environ.get("LP128_FIXV", -1))       # a voice whose pointer just steps one sample a frame (-1: none)
STCELL = int(os.environ.get("LP128_STCELL", 0))   # 1: a voice whose fraction is in a cell has its step in one too (ADC abs: no copies to patch)   # 1: the frame counter in X (DEX : BEQ), Y indexes the tables and is loaded with each trip value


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


def items(nch=4, tables=(2, 3), cells=False, counter=True, slowfetch=True, ldx=True, fast=()):
    """The frame's work.  nch channels; those in tables have a volume table
    (X indexed).  cells: fractions in bank cells (10 cycles, no state in the
    code) instead of operands (8, common block only)."""
    S0 = "FFFS" if slowfetch else "FFFF"
    L = []
    for c in range(nch):
        if c == FIXV:
            L.append(Item("p%dc" % c, "FFFFFF", ["INC f%d + 1" % c], kind="inc", c=c))      # a voice at the mix rate: one sample a frame
            continue
        if M192:
            L.append(Item("p%da" % c, "FFFF" + "FFFF", ["LDA frc", "ADC stc"], kind="pa", c=c))
            L.append(Item("p%db" % c, "FFFF", ["STA frc"], kind="pb", c=c))
            L.append(Item("p%dc" % c, "FFFFFFFF", ["BCC nc", "INC f + 1"], kind="pc", c=c))
            L.append(Item("p%dd" % c, "FFFFFF", ["INC f + 1 (or a dummy: its operand is patched)"], True, kind="inc", c=c))
            continue
        if cells and SPLITPA:
            L.append(Item("p%dl" % c, "FFFF", ["LDA frc%d" % c], kind="pa1", c=c))
            L.append(Item("p%da" % c, "FFFF", ["ADC stc%d" % c], kind="pa2", c=c))
            L.append(Item("p%db" % c, "FFFF", ["STA frc%d" % c], kind="pb", c=c))
        elif cells:
            L.append(Item("p%da" % c, "FFFFFFFF" if STCELL else "FFFFFF", ["LDA frc%d" % c, ".st%d_{v} ADC #0" % c], kind="pa", c=c))
            L.append(Item("p%db" % c, "FFFF", ["STA frc%d" % c], kind="pb", c=c))
        else:
            L.append(Item("p%da" % c, "FFFF", [".fr%d LDA #0" % c, ".st%d ADC #0" % c], True, kind="pa", c=c))
            L.append(Item("p%db" % c, "FFFF", ["STA fr%d + 1" % c], not PBFREE, kind="pb", c=c))
        L.append(Item("p%dc" % c, "FFFFFFFF", ["BCC nc%d_{v}" % c, "INC f%d + 1" % c, ".bk%d_{v}" % c], kind="pc", c=c))
    st = 0
    for c in range(nch):
        S = "FFFF" if c in fast else S0
        if c in tables:
            L.append(Item("f%d" % c, S, [".f%d LDX SIL" % c], True, kind="sum", stage=st, xd=True)); st += 1
            L.append(Item("v%d" % c, "FFFF", [".v%d ADC VOL, X" % c], True, kind="sum", stage=st)); st += 1
        else:
            L.append(Item("f%d" % c, S, [".f%d %s SIL" % (c, "LDA" if c == 0 else "ADC")], True, kind="sum", stage=st)); st += 1
    L.append(Item("sta", "FFFF", ["STA disp + 2"], kind="sum", stage=st))
    if counter and SPLITCNT:
        L.append(Item("dex", "FF", ["DEX"], kind="cnta"))
        L.append(Item("beq", "FF", ["BEQ svc_{v}"], kind="cntb"))
    elif counter:
        L.append(Item("cnt", "FFFF" if XCNT else "FFFFFFFF", ["INC cnt", "BEQ svc_{v}"], kind="cnt"))
    if XCNT:
        L.append(Item("ldx", "FF", ["LDY #OFF"], kind="ldx"))
        L.append(Item("ldon", "FF", ["LDY #ON"], kind="ldon"))
    elif ldx and tables:
        L.append(Item("ldx", "FF", ["LDX #OFF"], kind="ldx"))
    return L


class Sem:
    """What must hold for the code to mean what it says: (A's owner, the
    channel whose carry is pending, the sum's stage, X dirty)."""
    START = ("free", -1, 0, int(os.environ.get("LP128_X0", 0)))          # X: 0 = &36, 1 = dirty, 2 = holds a fetched byte not yet used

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
        if k == "pc2":
            return ("free", -1, st, xd) if cy == it.c and a == "free" else None
        if k == "sum":
            if it.stage != st:
                return None
            if st == 0 and a != "free":
                return None
            if st >= 1 and cy != -1 and it.asm[0].split()[-2 if "," in it.asm[0] else -2] != "STA" and "ADC" in it.asm[0]:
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
    def offwrite_ok(s):
        return s[3] == 0

    @staticmethod
    def write_ok(s, kind):
        if kind == "off":
            return s[3] == 0
        return s[3] == 3 if XCNT else True


def writes(trips, j, t0, t1, stretch=0):
    """The writes with slow cycle in [t0, t1): (W, kind).  trips: per period,
    "v" (level j), an int (fixed level) or None.  stretch: extra cycles put
    after the first period (to measure a shortfall; not a real frame)."""
    out = []
    n = len(trips)
    F = PERIOD * n + stretch
    for base in range(-F, 3 * F, F):
        for p, tr in enumerate(trips):
            if tr is None:
                continue
            sh = stretch if p >= 1 else 0
            lv = j if tr == "v" else tr
            out.append((base + PERIOD * p + sh + OFFW, "off"))
            out.append((base + PERIOD * p + sh + ONW + 2 * lv, "on"))
    return sorted(w for w in out if t0 <= w[0] < t1)


# ------------------------------------------------------------------ the search
class Block:
    """Sequence a set of items from t0, with the pinned writes ws, to finish
    (after the 3-cycle JMP) exactly at t1.  Returns the order (items and "W")
    or None."""

    def __init__(self, its, ws, t0, t1, sem0, nstage, endok=None, tail=3):
        self.its, self.ws, self.t0, self.t1, self.sem0, self.nstage = its, ws, t0, t1, sem0, nstage
        self.endok = endok or (lambda s: True)
        self.tail = tail
        self.seen = set()

    def solve(self):
        self.seen = set()
        r = self._go(0, 0, self.t0, self.sem0)
        return r

    def _go(self, mask, wi, t, s):
        key = (mask, wi, t, s)
        if key in self.seen:
            return None
        self.seen.add(key)
        n = len(self.its)
        wnext = self.ws[wi][0] if wi < len(self.ws) else None
        if mask == (1 << n) - 1 and wnext is None:
            gap = self.t1 - self.tail - t
            if gap >= 0 and gap != 1 and self.endok(s):
                return []
            return None
        lim = (wnext - 3) if wnext is not None else self.t1 - self.tail
        if t > lim:
            return None
        for i in range(n):
            if mask >> i & 1:
                continue
            it = self.its[i]
            if SPLITCNT:
                ka = next((k for k, o in enumerate(self.its) if o.kind == "cnta"), None)
                kb = next((k for k, o in enumerate(self.its) if o.kind == "cntb"), None)
                if it.kind == "cntb" and (ka is not None and not mask >> ka & 1):
                    continue
                if it.kind != "cntb" and ka is not None and kb is not None and (mask >> ka & 1) and not (mask >> kb & 1):
                    continue
                if it.kind == "cntb" and ka is None and kb is not None and False:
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


def paper(nch=4, tables=(2, 3), counter=True, slowfetch=True, trips=("v", "v"), stretch=0, levels=range(NL), want=False, fast=()):
    """The paper design: a whole copy per level.  Returns the dispatch time
    that fits every level (and the orders), or None."""
    its = items(nch, tables, counter=counter, slowfetch=slowfetch, fast=fast)
    nst = sum(1 for i in its if i.kind == "sum") - 1
    F = PERIOD * len(trips) + stretch
    for td in range(0, F):
        res = {}
        for j in sorted(levels, key=lambda q: -abs(q - 7)):
            ws = writes(trips, j, td - 3, td + F - 3, stretch)   # (the JMP is not a write)
            if any(td - 3 <= w + 1 and w - 3 < td for w, _ in writes(trips, j, td - 8, td + 8, stretch)):
                break                           # a write would fall inside the JMP
            b = Block(its, ws, td, td + F, Sem.START, nst, endok=lambda s: s == Sem.START)
            r = b.solve()
            if r is None:
                break
            res[j] = r
        else:
            return (td, res) if want else td
    return None


def cv(nch=4, tables=(2, 3), counter=True, slowfetch=True, trips=("v", 7), cells=(), levels=range(NL),
       vlast=True, verbose=False, first=True, stretch=0, fast=(), jp=3):
    """Common block + variants.  cells: channels whose fraction lives in a
    cell (so its update may sit in the variant).  vlast: the last table
    channel's ADC may sit in the variant (its operand is then patched in
    every copy when the volume changes).  Returns (tc, common order, te,
    {level: variant order}) or None."""
    its = []
    for c in range(nch):
        its += [i for i in items(nch, tables, cells=(c in cells), counter=counter, slowfetch=slowfetch, fast=fast)
                if i.kind in ("pa", "pa1", "pa2", "pb", "pc") and i.c == c]
    rest = [i for i in items(nch, tables, counter=counter, slowfetch=slowfetch, fast=fast) if i.kind not in ("pa", "pa1", "pa2", "pb", "pc")]
    its += rest
    sums = [i for i in its if i.kind == "sum"]
    nst = len(sums) - 1
    if vlast and tables and max(tables) == nch - 1:
        sums[-2].common = False
        sums[-2].patched = True
    F = PERIOD * len(trips) + stretch
    n = len(its)
    fixed = lambda t0, t1: [w for w in writes(trips, 0, t0, t1, stretch) if w in writes(trips, NL - 1, t0, t1, stretch)]
    var_at = lambda t0, t1: [w for j in levels for w in writes(trips, j, t0, t1, stretch) if w not in fixed(t0, t1)]
    found = []
    for tc in range(0, F):
        if var_at(tc - 4, tc + 3):
            continue
        # ---- every common block that starts at tc: DFS over (mask, wi, t, sem); a JMP may end it anywhere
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
            # end the block here?  (the JMP: t .. t + 3; nothing variable may fall in tc - 3 .. t + 3)
            if mask and all((mask >> i & 1) or not its[i].common for i in range(n)):
                if (wnext is None or t + jp <= wnext - 3) and not var_at(tc - 4, t + jp + 3):
                    ends.setdefault((mask, t, s), path)
            lim = (wnext - 3) if wnext is not None else tc + F
            for i in range(n):
                if mask >> i & 1:
                    continue
                if its[i].kind == "pa" and any(o.kind == "pa" and o.c < its[i].c and not mask >> k & 1 for k, o in enumerate(its)):
                    continue
                if M192 and (mask == 0) != (its[i].kind == "cnt"):
                    continue
                if SPLITCNT and its[i].kind in ("cnta", "cntb"):
                    continue                    # (the counter stays in the variants)
                s2 = Sem.step(s, its[i], nst)
                if s2 is None:
                    continue
                t2 = cost(its[i].cyc, t)
                if t2 <= lim:
                    stack.append((mask | 1 << i, wi, t2, s2, path + (i,)))
            if wnext is not None and t <= lim and Sem.write_ok(s, ws[wi][1]) and wnext + 2 - tc < F - 8 and not (M192 and mask == 0):
                stack.append((mask, wi + 1, wnext + 2, s, path + ("W",)))
        # ---- the variants for each
        for (mask, t, s), path in sorted(ends.items(), key=lambda e: -bin(e[0][0]).count("1")):
            te = t + jp
            vits = [its[i] for i in range(n) if not mask >> i & 1]
            res = {}
            for j in sorted(levels, key=lambda q: -abs(q - 7)):
                wsv = writes(trips, j, te - 3, tc + F - 3, stretch)
                b = Block(vits, wsv, te, tc + F, s, nst, endok=lambda q: q == Sem.START)
                r = b.solve()
                if r is None:
                    break
                res[j] = r
            else:
                order = [its[i] if i != "W" else "W" for i in path]
                found.append((tc, order, te, res))
                if first:
                    return found[0]
    return found or None


def spent(order, t0, ws):
    """(cycles in items, cycles in writes, alignment waits) of an order run from t0."""
    t, wi, work, wr, wait = t0, 0, 0, 0, 0
    for it in order:
        if it == "W":
            w = ws[wi][0]
            wi += 1
            wr += 5
            t = w + 2
        else:
            t2 = cost(it.cyc, t)
            nominal = len(it.cyc) + it.cyc.count("S")
            work += nominal
            wait += t2 - t - nominal
            t = t2
    return work, wr, wait


def nominal(its):
    return sum(len(i.cyc) + i.cyc.count("S") for i in its)


ROWS = [
    # (label, architecture, arguments, slow to search)
    ("PAPER (unsound: a whole copy per level, state in operands), as specified", "paper", dict(), False),
    ("PAPER, no frame counter", "paper", dict(counter=False), False),
    ("PAPER, every fetch from the bank (fast)", "paper", dict(slowfetch=False), False),
    ("4 ch, tables on 2 and 3, counter, ONE trip a frame", "cv", dict(trips=("v", None), jp=5), False),
    ("   the same with the sum as the level's page (no table: JMP abs)", "cv", dict(trips=("v", None), jp=3), False),
    ("   the same (JMP (table)), channel 0 always from the bank", "cv", dict(trips=("v", None), jp=5, fast=(0,)), False),
    ("   the same, no frame counter", "cv", dict(trips=("v", None), jp=5, counter=False), False),
    ("   the same, counter, volume table on channel 3 only", "cv", dict(trips=("v", None), jp=5, tables=(3,)), False),
    ("3 ch (tables on 1, 2), counter, one trip a frame", "cv", dict(nch=3, tables=(1, 2), trips=("v", None), jp=5), False),
    ("3 ch (tables on 1, 2), counter, one trip + a fixed one (half swing)", "cv", dict(nch=3, tables=(1, 2), trips=("v", 7), jp=5), False),
    ("4 ch, tables on 2 and 3, counter, one trip + a fixed one (half swing)", "cv", dict(trips=("v", 7), jp=5), True),
    ("3 ch (tables on 1, 2), counter, both trips vary (full swing)", "cv", dict(nch=3, tables=(1, 2), trips=("v", "v"), jp=5), True),
    ("4 ch, tables on 2 and 3, counter, both trips vary (full swing)", "cv", dict(trips=("v", "v"), jp=5), True),
]
MAXST = 16


def _row(r):
    label, arch, kw, slow = r
    nm = lambda o: " ".join(i if i == "W" else i.name for i in o)
    for st in range(0, MAXST + 2, 2):
        if arch == "paper":
            td = paper(stretch=st, **kw)
            if td is not None:
                return label, st, "dispatch at %d" % td
        else:
            nch = kw.get("nch", 4)
            for cells in ((), (nch - 1,), tuple(range(nch))):
                x = cv(stretch=st, cells=cells, **kw)
                if x:
                    return label, st, "fractions in cells: %s; common %d..%d [%s]; variant [%s]" % (
                        list(cells), x[0], x[2], nm(x[1]), nm(x[3][7]))
    return label, None, ""


def survey(slow=False):
    import multiprocessing
    its = items()
    print("Frame = 128 cycles; off-write at %d, on-write at %d + 2j (mod 64, clkh stamps); a write or main-RAM fetch is 5 cycles" % (OFFW, ONW))
    print("when its slow cycle is in phase, 6 when it is not.  Nominal work of the full design (4 channels, tables on 2 and 3):")
    for nm, ks in (("fractions 4 x (LDA # : ADC # : STA)", ("pa", "pb")), ("4 x (BCC : INC / stub)", ("pc",)),
                   ("fetches and sum (LDA, ADC, LDX + ADC,X, LDX + ADC,X) + STA into the JMP", ("sum",)),
                   ("frame counter INC : BEQ", ("cnt",)), ("LDX #&36", ("ldx",))):
        print("   %-75s %3d" % (nm, nominal([i for i in its if i.kind in ks])))
    print("   %-75s %3d" % ("four &FE07 writes", 20))
    print("   %-75s %3d" % ("JMP to the next level's copy", 3))
    print("   %-75s %3d   (before any phase wait: there are 8 slow instructions)" % ("total", nominal(its) + 23))
    print()
    print("Exhaustive search over instruction orders.  +N = does not fit; fits if N cycles are added after the first period")
    print("(a measure of the shortfall, not a usable frame).  Fractions 'in cells' cost 10 cycles instead of 8.")
    rows = [r for r in ROWS if slow or not r[3]]
    with multiprocessing.Pool(min(len(rows), os.cpu_count() or 2)) as pool:
        for label, st, how in pool.imap(_row, rows):
            res = "FITS" if st == 0 else ("more than +%d" % MAXST if st is None else "+%d" % st)
            print("  %-70s %-6s %s" % (label, res, how))


if __name__ == "__main__":
    import functools
    print = functools.partial(print, flush=True)
    survey("--all" in sys.argv)

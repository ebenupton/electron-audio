#!/usr/bin/env python3
"""LPT3: the Lost Patrol player.  lpt2.py's 128-cycle tracker with two frames ("modes") that the song
switches between:

  A   four variable-rate voices, volume tables on voices 2 and 3
  B   "drum mode": voices 0, 1, 3 variable-rate, voice 2 FIXED-rate (one
      sample a frame: INC only), volume tables on voices 0, 2 and 3

Voice 1 is the bank voice (channel 0) in both.  B runs whenever channels 1-3
have at most two tonal notes: the drum goes on the fixed-rate voice, exact
and with a table, and both other notes have tables.  A runs when all three
of those channels are tonal.

Each mode has its own common block, variants and hold-last variants, and
its own set of record handlers (their tails enter that mode's code).  A
switch is just records of the other mode's set: JV first (from then on the
held frames are the new mode's), then the pointers, steps and tables of the
notes that are sounding, which the compiler knows.

Handlers are overlaid: the half that runs in the stream bank and the half
that runs in the mixer's bank share addresses (two assemblies, IMG = 0 / 1).

  lpt3.py [--rows N] [--check] [--flag 1] [--score] [--wav] [--plain]

The stored bytes (samples, volume tables, level table) are lpopt.py's, from
data/lpt3-opt.npz, or from the file LPT_OPT names; --plain builds with the
values computed here instead (at a stored gain of 2).

Pitch.  A held frame moves no sample pointer, so every note would play flat
by the share of held frames in its life.  Each note's step is raised to make
up for that: by the factor data/lpt3-pmap.json gives for it (a note is named
"row,channel"), or by PITCH if it is not there.  pitchmap() measures the
factors from a pass; with LPT_PMAP=FILE the pass reads FILE and then writes
its own measurements to it, so a few runs in a row re-tune the tune.

The rest of what is tuned (see the constants below and lpt.py's LOOP and
RHO): LPT_PITCH, LPT_FADER, LPT_COPYR, LPT_TRIM (data/lpt3-used.json),
LPT_LOOP, LPT_RHO, LPT_PRE.  The defaults are the shipped disc's.
"""
import argparse, json, os, re, subprocess, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
OUT = os.path.join(ROOT, "build", "lpt3")
OPTFILE = os.path.join(ROOT, "data", "lpt3-opt.npz")        # lpopt.py's result, as shipped
OPT = None                      # the file of optimised bytes the compiler takes (main sets it; None: the computed values)
LOG = False                     # True: the compiler keeps the read log (lpopt.py sets it)
sys.path.insert(0, HERE)
import lpt2
from lpt2 import G, lpt, lprt, Seq, FS, ON, OFF, NL, MAIN0, MAIN1, LOSPLIT, SIL, KV, NATIVE, DRUMS, Opt, BEEBASM, TRIPS, BANKSMP

T, F = 4, 128
BV = 1
DATA = os.path.join(ROOT, "data")
PITCH = float(os.environ.get("LPT_PITCH", 1.0092))  # held frames move no pointer: every step is raised by this to make up for them...
PMAPFILE = os.path.join(DATA, "lpt3-pmap.json")     # ...or note by note, from an earlier pass's count of held frames in each note's life
PMAP = os.environ.get("LPT_PMAP") or PMAPFILE       # (pitchmap()).  A file named by LPT_PMAP is rewritten after each pass, unless LPT_PMAP_KEEP is set.
SIL = 0x0100                    # the main-RAM voices' silent page: the stack page, filled by the start block (no stack use after it)
lpt.SILFILL = True
FADE, FADEP, FADER = [0, 7, 16, 24, 32, 40, 48, 56], 381, float(os.environ.get("LPT_FADER", 0.43749))     # (see makemem: the rate of that copy; 0: none)
TRIMFILE = os.environ.get("LPT_TRIM") or os.path.join(DATA, "lpt3-used.json")
TRIM = json.load(open(TRIMFILE)) if os.path.exists(TRIMFILE) else {}     # {sample: the bytes of it the tune ever reads} (LPT_TRIM=none: all of each)
WRAPS = (3,)                    # samples whose loop need not end on a page: the pointer is set back as it passes the end
MODES = {"A": dict(frame="frame-x23b.json", tab=(2, 3), fix=None),
         "B": dict(frame="frame-drum.json", tab=(0, 2, 3), fix=2)}
MANGLE = re.compile(r"\b(common|ctail|jv|f[0-3]|fr[0-3]|st[0-3]|v[0-3]|frc3|stc3|(?:nc|bk)[0-3]_\w+|S_[vxs]\d+|V\d+|HL\d+|VTABL|VTABM|VTAB)\b")
LATE = 999                      # (off: a chord note joining part-way was "super noticeable" on the machine; the note stays out)
NLV = NL                        # all 15 levels: where the deepest would be cut late by an event, its variant ends BNE common (see Mode.build)


def mangle(lines, m):
    return [MANGLE.sub(lambda g: g.group(1) + m, l) for l in lines]


class Mode:
    """One frame: lpt2.Player's generator with the mode's voices."""

    def __init__(self, name):
        self.name = name
        cfg = MODES[name]
        self.tab, self.fix = cfg["tab"], cfg["fix"]
        fr = json.load(open(os.path.join(lpt.FRAMES, cfg["frame"])))
        G.FIXV = -1 if self.fix is None else self.fix
        it = {i.name: i for i in G.items(4, self.tab, fast=(BV,))}
        it.update({i.name: i for i in G.items(4, self.tab, cells=True, fast=(BV,)) if i.name in ("p3l", "p3a", "p3b", "p3c")})
        G.FIXV = -1
        cv = lambda o: [x if x == "W" else it[x] for x in o]
        self.tc, self.te = fr["tc"], fr["te"]
        self.corder = cv(fr["common"])
        self.vorders = {int(j): cv(o) for j, o in fr["var"].items()}
        names = fr["common"]
        assert names.index("sta") > names.index("v3") and names[-2:] == ["W", "ldon"] and names.count("W") == 1
        assert all(names.index("f%d" % c) < names.index("sta") for c in range(4))
        self.var = [c for c in range(4) if c != self.fix]              # the variable-rate voices
        self.oper = [c for c in self.var if ("p%da" % c) in it and it["p%da" % c].kind == "pa"]   # fraction and step in operands
        seq = [i for i in self.corder + self.vorders[7] if i != "W"]
        cy, self.cin = None, {}
        for x in seq + seq:
            if x.kind in ("pa", "pa2"):
                self.cin[x.c] = cy
                cy = None
            elif x.kind == "pc":
                cy = 1
            elif x.kind == "sum" and "ADC" in x.asm[0]:
                cy = 0
        assert all(v in (0, 1) for v in self.cin.values()) and self.cin[BV] == 1, self.cin
        self.kinds = (["PAGE%d" % c for c in range(4)] + ["NOPW", "NOPL"] + ["LO%d" % c for c in range(4)] + ["HI%d" % c for c in range(4)]
                      + ["FR%d" % c for c in self.var] + ["ST%d" % c for c in self.var]
                      + ["VLO%d" % c for c in self.tab] + ["VHI%d" % c for c in self.tab] + ["JV", "NXA", "NXB", "NXC", "RSA", "RSB", "RSC", "BANK"])

    def item(self, q, it, tag):
        k, c = it.kind, getattr(it, "c", None)
        t0 = q.t
        if k == "pa1":
            q.op("LDA frc3", "FFFF")
        elif k == "pa2":
            q.op("ADC stc3", "FFFF")
        elif k == "cnta":
            q.op("DEX", "FF")
        elif k == "cntb":
            q.op("BEQ S_%s" % tag, "FF")
            q.L.append("    ASSERT HI(P%%) = HI(S_%s)" % tag)
        elif k == "pa":
            q.op(".fr%d LDA #0" % c, "FF"); q.op(".st%d ADC #127" % c, "FF")
        elif k == "pb":
            q.op("STA frc3" if c not in self.oper else "STA fr%d + 1" % c, "FFFF")
        elif k == "pc":
            q.op("BCC nc%d_%s" % (c, tag), "FF")
            q.L.append("    ASSERT HI(P%%) = HI(nc%d_%s)" % (c, tag))
            q.op("INC f%d + 1" % c, "FFFFFF")
            q.L.append(".bk%d_%s" % (c, tag))
            self.stubs.append(".nc%d_%s SEC : JMP bk%d_%s" % (c, tag, c, tag))
        elif k == "inc":
            q.op("INC f%d + 1" % c, "FFFFFF")
        elif k == "sum":
            if it.name == "sta":
                q.op("STA jv + 1", "FFFF")
            elif it.name[0] == "f":
                c = int(it.name[1])
                o = "LDY" if c in self.tab else ("LDA" if it.stage == 0 else "ADC")
                if c == BV:
                    q.op(".f%d %s SMPB" % (c, o), "FFFF")
                else:
                    q.op(".f%d %s &%04X" % (c, o, SIL), "FFFS")
            else:
                q.op(".v%s %s VOL, Y" % (it.name[1], "LDA" if it.stage == 1 and it.name[1] == "0" else "ADC"), "FFFF")
        elif k == "ldx":
            q.op("LDY #OFF", "FF")
        elif k == "ldon":
            q.op("LDY #ON", "FF")
        else:
            raise ValueError(k)
        assert q.t == G.cost(it.cyc, t0), (it.name, q.t, t0)

    run = lpt2.Player.run

    def build(self):
        """Returns (common lines, level blocks [(V + stub lines, HL lines)], stub end times, the on-writes' ends, the
        off-write's cycle, where the common block reaches it, the levels that slip)."""
        tc, te = self.tc, self.te
        self.stubs, self.slip = [], set()
        wsC = [w for w in G.writes(TRIPS, 0, tc, tc + F) if w in G.writes(TRIPS, NL - 1, tc, tc + F)][:1]
        q = Seq(tc)
        self.run(q, self.corder, wsC, "c", ".ctail")
        assert q.t == te - 5, (q.t, te)
        self.tct, self.Wc = q.tlabel, wsC[0][0]
        self.common = self.stubs + [".common"] + q.L + [".jv JMP (VTAB + 129)"]
        self.lev, self.ends = {}, {}
        for j in range(NLV):
            self.stubs = []
            order = self.vorders[j]
            ws = G.writes(TRIPS, j, te - 3, tc + F - 3)
            q = Seq(te)
            self.run(q, order, ws, "v%d" % j)
            q.padto(tc + F - 3)
            V = [".V%d" % j] + q.L + ["    JMP common"] + self.stubs
            ci = [i for i, x in enumerate(order) if x != "W" and x.kind == "cntb"][0]
            qq = Seq(te)
            self.stubs = []
            self.run(qq, order[:ci + 1], ws[:sum(1 for x in order[:ci] if x == "W")], "x%d" % j)
            self.stubs = []
            q = Seq(qq.t + 1)
            rest = order[ci + 1:]
            if self.run(q, rest, ws[len(ws) - sum(1 for x in rest if x == "W"):], "s%d" % j):
                self.slip.add(j)
            self.bne = False
            if j == NL - 1 and j in self.slip:
                # The deepest level, with the write straight after BEQ: an event's taken branch would make the cut
                # late, past the end of the tick.  So this variant sits just before the common block and ends
                # DEX / NOP / write / BNE common: the branch TAKEN is the frame going on (3 cycles, as the JMP was),
                # not taken is the event, a cycle early and after the write.
                assert order[-1] == "W" and order[-2].kind == "cntb" and order[-3].kind == "cnta"
                self.stubs = []
                q = Seq(te)
                self.run(q, order[:-2], [], "v%d" % j)
                q.op("NOP", "FF")
                assert q.write(ws[-1][0]) == 0
                q.op("BNE common", "FFF")
                q.L.append("    ASSERT HI(P%) = HI(common)")
                assert q.t == tc + F, q.t
                V = [".V%d" % j] + q.L
                st = list(self.stubs)
                q = Seq(tc + F - 1)
                self.stubs = st
                self.slip.discard(j)
                self.bne = True
            self.lev[j] = (V, q, list(self.stubs), ws)
            self.ends[j] = q.t

    def handler(self, nm, t0):
        """(stream-bank half, mixer-bank half) of a record's handler, as Seqs; the first ends with the write that pages back."""
        tgt = {"LO%d" % c: "f%d + 1" % c for c in range(4)}
        tgt.update({"HI%d" % c: "f%d + 2" % c for c in range(4)})
        tgt.update({"FR%d" % c: ("fr%d + 1" % c if c in self.oper else "frc3") for c in self.var})
        tgt.update({"ST%d" % c: ("st%d + 1" % c if c in self.oper else "stc3") for c in self.var})
        tgt.update(JV="jv + 1", BANK="sbank")
        tgt.update({"VLO%d" % c: "v%d + 1" % c for c in self.tab})
        tgt.update({"VHI%d" % c: "v%d + 2" % c for c in self.tab})
        s, m = Seq(t0), []
        if nm.startswith("PAGE") or nm == "NOPW":
            s.op("INX", "FF"); s.op("INX", "FF"); s.op("STX si", "FFFF"); s.op("TAX", "FF")
            if nm != "NOPW":
                m.append(("INC f%s + 2" % nm[4], "FFFFFF"))
        elif nm == "NOPL":
            s.op("INX", "FF"); s.op("STX si", "FFFF"); s.op("LDX #255", "FF")
        elif nm in ("NXA", "NXB"):
            s.op("INC r%d + 2" % (1 if nm == "NXA" else 2), "FFFFFF"); s.op("INX", "FF"); s.op("STX si", "FFFF"); s.op("LDX #0", "FF")
        elif nm == "NXC":
            s.op("INC r0 + 2", "FFFFFF"); s.op("LDX #0", "FF"); s.op("STX si", "FFFF")
        elif nm in ("RSA", "RSB"):
            s.op("LDA #HI(STRM0S)", "FF"); s.op("STA r%d + 2" % (1 if nm == "RSA" else 2), "FFFF")
            s.op("INX", "FF"); s.op("STX si", "FFFF"); s.op("LDX #0", "FF")
        elif nm == "RSC":
            s.op("LDA #HI(STRM0S)", "FF"); s.op("STA r0 + 2", "FFFF"); s.op("LDX #253", "FF"); s.op("STX si", "FFFF"); s.op("LDX #0", "FF")
        elif nm == "BANK":
            s.op("LDX #0", "FF"); s.op("STX si", "FFFF")
            m.append(("STY sbank", "FFFF"))
        else:
            s.op("INX", "FF"); s.op("INX", "FF"); s.op("INX", "FF"); s.op("STX si", "FFFF"); s.op("TAX", "FF")
            m.append(("STY %s" % tgt[nm], "FFFF"))
        return s, m


class Player:
    nchain = 3

    def __init__(self):
        self.modes = {m: Mode(m) for m in MODES}
        for md in self.modes.values():
            md.build()
        a, b = self.modes["A"], self.modes["B"]
        assert (a.tc, a.te, a.Wc, a.tct) == (b.tc, b.te, b.Wc, b.tct), "the two frames' fixed times differ"
        self.tc, self.te = a.tc, a.te
        self.KINDS = [m + k for m in MODES for k in self.modes[m].kinds]

    def source(self, dly, sizes=None):
        tc, te = self.tc, self.te
        A = self.modes["A"]
        ends = [e for md in self.modes.values() for e in md.ends.values()]
        onend = [G.writes(TRIPS, j, te - 3, tc + F - 3)[0][0] + 2 for j in range(NLV)]
        TH = next(t for t in range(tc + F, tc + F + 16) if all(t - 3 - e >= 0 and t - 3 - e != 1 for e in ends)
                  and all(t - 3 - o >= 0 and t - 3 - o != 1 for o in onend))
        self.TH = TH
        s = Seq(TH)
        s.op("LDA sbank", "FFFF"); s.op("STA ULA_PG", "FFFS")
        for c in ("FFFF", "FFFF", "FFFF", "FFFF", "FFFF", "FFFFF"):
            s.op("", c)
        t0 = s.t
        # ---- the handlers: both halves of each, timed
        parts = {}
        for m, md in self.modes.items():
            for k in md.kinds:
                parts[m + k] = md.handler(k, t0)
        ts = max(sq.t for sq, _ in parts.values())
        while any(ts - sq.t == 1 for sq, _ in parts.values()):
            ts += 1
        halves, spare = {}, []
        for nm in self.KINDS:
            sq, mm = parts[nm]
            m = nm[0]
            sq.padto(ts)
            sq.op("LDA #0", "FF")
            sq.op("STA ULA_PG", "FFFS")
            q = Seq(sq.t)
            for a_, c_ in mm:
                q.op(a_, c_)
            q.padto(sq.t + 6)
            q.op("CPX #1", "FF")
            q.op("LDA #HI(VTABM)", "FF"); q.op("ADC #0", "FF"); q.op("STA jv + 2", "FFFF")
            q.op("LDY #OFF", "FF")
            slack = A.Wc + F - 3 - 3 - q.t
            if slack == 1 and A.tct == A.Wc - 4:
                slack = 0
            assert slack >= 0 and slack != 1, ("a held frame is %d cycles too long" % -slack, nm)
            q.pad(slack)
            spare.append(slack)
            halves[nm] = (sq.L, mangle(q.L + ["    JMP ctail"], m))
        self.spare = min(spare)
        # ---- the mixer's blocks
        mb = []
        for j in range(NLV):
            W = G.writes(TRIPS, j, te - 3, tc + F - 3)[0][0]
            q = Seq(te)
            q.write(W)
            q.padto(TH - 3)
            mb.append([".HM%d" % j] + q.L + ["    JMP svc"])
        for m, md in self.modes.items():
            for j in range(NLV):
                V, q, st, ws = md.lev[j]
                q = Seq(q.t)
                q.L = list(md.lev[j][1].L)
                q.padto(TH - 3)
                blk = V + [".S_v%d" % j] + q.L + ["    JMP svc"] + st
                if j == NL - 1 and md.bne:
                    md.top = blk                # (it goes in front of the common block: its BNE reaches it)
                else:
                    mb.append(mangle(blk, m))
                W = ws[0][0]
                q = Seq(te)
                fix = [("LDA #HI(VTAB)", "FF"), ("STA jv + 2", "FFFF"), ("SEC", "FF")]
                first = W - 3 - te >= 8 and W - 3 - te - 8 != 1
                if first:
                    for a_, c_ in fix:
                        q.op(a_, c_)
                q.write(W)
                if not first:
                    for a_, c_ in fix:
                        q.op(a_, c_)
                q.padto(tc + F - 3)
                mb.append(mangle([".HL%d" % j] + q.L + ["    JMP common"], m))
        nh = len(self.KINDS)
        S = ["\\ LPT3 player (generated by tools/lpt3.py)", "ULA_PG = &FE05 : ULA_CT = &FE06 : ULA_MC = &FE07", "ON = &32 : OFF = &36",
             "ORG &8000", "    JMP init", ".si EQUB 0",
             ".svc", "    LDA sbank", "    STA ULA_PG", "    LDX si", ".r0 LDA STRM0S, X", "    STA jh + 1",
             ".r2 LDY STRM0S + 2, X", ".r1 LDA STRM0S + 1, X", ".jh JMP (HTAB)", ".HTAB"]
        self.mfaddr = []
        if not sizes:                       # first pass: the halves end to end, to measure them
            S += ["    EQUW hS%d" % i for i in range(nh)]
            for i, nm in enumerate(self.KINDS):
                S += [".hS%d" % i] + halves[nm][0] + [".hM%d" % i] + halves[nm][1] + [".hE%d" % i]
            S += ["hend = P%"]
        else:
            hs, hm = sizes[:nh], sizes[nh:2 * nh]
            stride = max(max(hs), max(hm))
            base = 0x8000 + 4 + 28 + 2 * nh + max(hs)       # (JMP init, si, svc and the reader, HTAB)
            anchor = [base + i * stride for i in range(nh)]
            S += ["    EQUW &%04X" % (anchor[i] - hs[i]) for i in range(nh)]
            S += ["ASSERT P%% <= &%04X" % (anchor[0] - hs[0])]
            for i, nm in enumerate(self.KINDS):
                S += ["IF IMG = 0", "ORG &%04X" % (anchor[i] - hs[i])] + halves[nm][0] + ["ASSERT P%% = &%04X" % anchor[i], "ELSE",
                      "ORG &%04X" % anchor[i]] + halves[nm][1] + ["ENDIF"]
                self.mfaddr.append(anchor[i] - 4)           # (the operand of the LDA # before the three-byte write)
            S += ["ORG &%04X" % (anchor[-1] + stride), "hend = P%"]
        S += ["ASSERT HI(HTAB + %d) = HI(HTAB)" % (2 * nh - 1), ".sbank EQUB 0"]       # (the mixer's cells: in the spare of this region)
        for m in MODES:
            S += [".frc3%s EQUB 0" % m, ".stc3%s EQUB 128" % m]
        S += ["ALIGN &100", ".STRM0S"]
        ini = [".init", "    SEI", "    LDA #ON : STA ULA_MC", "    LDY #0 : STY ULA_CT", "    LDY &7E : BEQ i0"]
        ini += ["    NOP"] * 15 + ["    JMP i0", ".i0", "    ASSERT HI(i0) = HI(init)"] + ["    NOP"] * dly + ["    JMP svc"]
        blocks = [mangle(getattr(self.modes[m], "top", []) + self.modes[m].common, m) for m in MODES] + mb + [ini]
        bs = sizes[2 * nh:] if sizes else None
        if bs:
            pages = []
            for i in sorted(range(len(blocks)), key=lambda i: -bs[i]):
                pg = next((p for p in pages if p[0] + bs[i] <= 256), None)
                if pg is None:
                    pg = [0, []]
                    pages.append(pg)
                pg[0] += bs[i]
                pg[1].append(i)
            order = [(i, k == 0) for pg in pages for k, i in enumerate(pg[1])]
        else:
            order = [(i, True) for i in range(len(blocks))]
        for i, new in order:
            S += ["ALIGN &100" if new else "", ".BS%d" % i] + blocks[i] + [".BE%d" % i]
        S += ["ALIGN &100"]
        for m in MODES:
            S += [".VTAB%s" % m, "    SKIP 256", ".VTABM%s" % m, "    SKIP 256", ".VTABL%s" % m, "    SKIP 256"]
        S += [".VOL", "    SKIP 512", ".SMPB"]
        S += ['PRINT "LPSYM", "VOL", ~VOL, "STRM0S", ~STRM0S, "SMPB", ~SMPB, "HTAB", ~HTAB, "sbank", ~sbank, "hend", ~hend, '
              + ", ".join('"VTAB%s", ~VTAB%s' % (m, m) for m in MODES)]
        S += ['PRINT "LPHM", ' + ", ".join("~HM%d" % j for j in range(NLV))]
        for m in MODES:
            for nm in ("V", "HL"):
                S += ['PRINT "LP%s%s", ' % (nm, m) + ", ".join("~%s%d%s" % (nm, j, m) for j in range(NLV))]
        if not sizes:
            for lab, n in (("hM%d - hS%d", nh), ("hE%d - hM%d", nh)):
                for i in range(0, n, 12):
                    S += ['PRINT "LPU", ' + ", ".join("~(%s)" % (lab % (k, k)) for k in range(i, min(i + 12, n)))]
        else:
            S += ['PRINT "LPU", 0']
        for i in range(0, len(blocks), 12):
            S += ['PRINT "LPW", ' + ", ".join("~(BE%d - BS%d)" % (k, k) for k in range(i, min(i + 12, len(blocks))))]
        S += ['IF IMG = 0', 'SAVE "build/lpt3/code0.bin", &8000, SMPB', 'ELSE', 'SAVE "build/lpt3/code1.bin", &8000, SMPB', 'ENDIF']
        return "\n".join(S)


def assemble(pl, dly):
    sizes = None
    for p in range(2):
        open(os.path.join(OUT, "player.asm"), "w").write(pl.source(dly, sizes))
        for img in ((1,) if p == 0 else (0, 1)):
            r = subprocess.run([BEEBASM, "-i", "build/lpt3/player.asm", "-v", "-D", "IMG=%d" % img], cwd=ROOT, capture_output=True, text=True)
            txt = r.stdout + r.stderr
            if r.returncode:
                sys.exit("\n".join(txt.splitlines()[-25:]))
        hx = lambda k: [int(x, 16) for l in txt.splitlines() if l.startswith(k) for x in re.findall(r"&([0-9A-F]+)", l[len(k):])]
        if p == 0:
            sizes = hx("LPU") + hx("LPW")
    line = [l for l in txt.splitlines() if l.startswith("LPSYM")][0]
    sym = {k: int(v, 16) for k, v in re.findall(r"([A-Za-z0-9]+)&([0-9A-F]+)", line[5:])}
    sym["HM"] = hx("LPHM")
    for m in MODES:
        sym["V" + m], sym["HL" + m] = hx("LPV" + m), hx("LPHL" + m)
    sym["MF"] = list(pl.mfaddr)
    sym["STRM0"] = sym["STRM0S"]
    rd = lambda n: open(os.path.join(OUT, n), "rb").read()
    return (rd("code0.bin"), rd("code1.bin")), sym


# ------------------------------------------------------------------ the compiler
COPYA = 32
COPYV, COPYR = 48, (float(os.environ.get("LPT_COPYR", 0.45439)), 1.0)
                                # the pad again (attack and one turn of its loop), pre-scaled to volume 48 and stored at
                                # about 0.454 of its rate: the rate at which the notes that use it (see Compiler.choose),
                                # corrected for their held frames, step nearest to whole numbers.


class Compiler(lpt2.Compiler):
    def __init__(self, *a, **k):
        self.pseg, self.plife, self.hfr = {}, {}, []
        self.pmap = json.load(open(PMAP)) if os.path.exists(PMAP) else {}
        super().__init__(*a, **k)

    def rlen(self, kind):
        return lpt2.Compiler.rlen(self, kind[1:])

    def makemem(self, sg):
        """Main RAM from the end of the start block (it does not fill its two pages) to &7FFF: the pad's pre-scaled
        copy first, then the samples in the order that wastes least on the pad's loop alignment, the silent page last."""
        import itertools
        from scipy import signal
        lm = np.frombuffer(sg["mem"], np.uint8)
        SMPB = self.sym["SMPB"]
        bm, self.binfo = bytearray([32] * 256), {}
        for s_ in BANKSMP:
            sm = sg["smp"][s_]
            a = sm["addr"] - lprt.Cfg.main0
            self.binfo[s_] = dict(base=SMPB + len(bm), n=sm["n"], loop=None, nat=64)
            bm += lpt.scale(lm[a:a + sm["n"]], 64, 64).tobytes()
        assert len(bm) <= 0xC000 - SMPB, "the mixer's bank: samples %d bytes, room for %d" % (len(bm), 0xC000 - SMPB)
        self.bmem, self.used2 = bm, len(bm)
        # ---- the pad's copy: its attack and the rest of the first row at volume 32, then a turn of the loop at 48
        sm = sg["smp"][3]
        a, (ls, ll) = sm["addr"] - lprt.Cfg.main0, sm["loop"]
        q = lm.astype(float) - 64.0
        import math
        lc = int(round(ll * COPYR[0] / COPYR[1]))               # the copy's loop: a whole number of bytes
        g_ = math.gcd(lc, ll)
        y = signal.resample_poly(np.concatenate([q[a:a + ls]] + [q[a + ls:a + ls + ll]] * 3), lc // g_, ll // g_)
        rate = lc / ll
        pre = int(round(lpt.RF * 243 * rate / 256))             # the first row, at the pitch the copy is for
        n = pre + int(round(ll * rate))
        copy = lpt.scale(64.0 + y[:pre], COPYA, COPYA).tobytes() + lpt.scale(64.0 + y[pre:n], COPYV, COPYV).tobytes()
        # ---- the fade-in chord's third note (FADE: its volumes row by row, then held): from its second row on, the
        # fade baked in, then a turn of the loop at the last volume.  It starts a row late, where the fade leaves silence.
        copyb = b""
        if FADER:
            exb = lprt.PAULA / FADEP * sm["ratio"] / sg["FM"]          # stored bytes of the pad a frame, for that note
            ok_ = [k * lpt.RF * exb for k in range(len(FADE) + 1)]
            src = np.concatenate([q[a:a + ls]] + [q[a + ls:a + ls + ll]] * 4)
            lcb = int(round(ll * FADER))
            g_ = math.gcd(lcb, ll)
            o1 = int(round(ok_[1]))
            yb = signal.resample_poly(src[o1:int(ok_[len(FADE)]) + 2 * ll], lcb // g_, ll // g_)
            rb = lcb / ll
            cut = [int(round((ok_[k] - o1) * rb)) for k in range(1, len(FADE) + 1)]
            for k in range(1, len(FADE)):
                copyb += lpt.scale(64.0 + yb[cut[k - 1]:cut[k]], FADE[k], FADE[k]).tobytes()
            copyb += lpt.scale(64.0 + yb[cut[-1]:cut[-1] + lcb], FADE[-1], FADE[-1]).tobytes()
            self.copyb = dict(n=len(copyb), ls=cut[-1], loop=None, nat=FADE[-1], wrap=True, rate=rb, src0=o1 << 8)
        # ---- the layout
        lpt.startblock(0)
        g0 = lpt.PARK0 + lpt.SBLEN
        data, meta = {}, {}
        for s_ in (3, 6, 4, 5, 2):
            sm = sg["smp"][s_]
            a = sm["addr"] - lprt.Cfg.main0
            nat = NATIVE.get(s_, 64)
            n_ = sm["loop"][0] + sm["loop"][1] if sm["loop"] else min(sm["n"], TRIM.get(str(s_), 1 << 20))
            data[s_], meta[s_] = lpt.scale(lm[a:a + n_], nat, nat).tobytes(), dict(n=n_, loop=sm["loop"], nat=nat)
        best = None
        for perm in itertools.permutations(data):
            ad, pos = g0 + len(copy) + len(copyb), {}
            for s_ in perm:
                if meta[s_]["loop"] and s_ not in WRAPS:
                    ad += -(ad + meta[s_]["loop"][0]) & 255
                pos[s_] = ad
                ad += len(data[s_])
            if best is None or ad < best[0]:
                best = (ad, pos)
        end, pos = best
        assert end <= MAIN1, "main RAM: the samples end at &%04X" % end
        img = bytearray([32] * (MAIN1 - g0))
        img[0:len(copy)] = copy
        img[len(copy):len(copy) + len(copyb)] = copyb
        if FADER:
            self.copyb["base"] = g0 + len(copy)
        info = {}
        for s_, ad in pos.items():
            img[ad - g0:ad - g0 + len(data[s_])] = data[s_]
            info[s_] = dict(base=ad, **meta[s_])
            if s_ in WRAPS and meta[s_]["loop"]:
                info[s_].update(wrap=True, ls=meta[s_]["loop"][0])
        self.copy = dict(base=g0, n=n, ls=pre, loop=None, nat=COPYV, wrap=True, rate=rate)
        self.gap = bytes(img[:MAIN0 - g0])
        self.free_main = MAIN1 - end
        return bytes(img[MAIN0 - g0:]), info, end - g0 + 256

    def sinfo(self, nt):
        return self.copyb if nt.get("copy") == "B" else self.copy if nt.get("copy") else lpt2.Compiler.sinfo(self, nt)

    def thr(self, v):
        nt = self.note_of(v)
        si = self.sinfo(nt)
        if si.get("wrap"):                      # a loop that does not end on a page: the pointer is set back as it passes the end
            E = si["base"] + si["n"]
            if self.V[v]["hi"] >= E >> 8:
                return (E & 255) << 8, ("WRAP", E)
            return 65536, ("PAGE",)
        return lpt2.Compiler.thr(self, v)

    def act(self, v):
        t, a = self.thr(v)
        if a[0] != "WRAP":
            return lpt2.Compiler.act(self, v)
        V = self.V[v]
        si = self.sinfo(self.note_of(v))
        new = si["base"] + si["ls"] + ((V["hi"] << 8 | V["lo"]) - a[1])
        if V["lo"] != new & 255:
            self.emit("LO%d" % v, new & 255)
            V["lo"] = new & 255
        self.emit("HI%d" % v, new >> 8)
        V["hi"] = new >> 8
        V["pend"] = V["pre"] = False
        self.stats["wrap"] = self.stats.get("wrap", 0) + 1

    def table(self, v, nat):
        n0 = len(self.tabs)
        k = lpt2.Compiler.table(self, v, nat)
        if len(self.tabs) > n0 and getattr(self, "opttab", None) is not None:
            self.tabdata[-1] = self.opttab[n0].astype(np.uint8)        # (the optimised table in place of the computed one)
        return k

    def init2(self):
        pl = self.pl
        self.Vm = {m: [dict(lo=0, hi=SIL >> 8, fr=0, st=128, ch=None, pend=False, pre=False) for _ in range(4)] for m in MODES}
        self.vtm = {m: {c: (64, 64) for c in pl.modes[m].tab} for m in MODES}
        self.SILB = self.sym["SMPB"]
        self.M[self.SILB:self.SILB + len(self.bmem)] = np.frombuffer(bytes(self.bmem), np.uint8)
        self.M[MAIN0 - len(self.gap):MAIN0] = np.frombuffer(self.gap, np.uint8)
        self.M[SIL:SIL + 256] = 32
        for m in MODES:
            self.Vm[m][BV]["hi"] = self.SILB >> 8
            if pl.modes[m].fix is not None:
                self.Vm[m][pl.modes[m].fix]["st"] = 256
        assert not any(NL - 1 in md.slip for md in pl.modes.values())
        self.LT = lpt.leveltab(self.C, NL)
        if OPT:                                     # lpopt.py's result: every sample byte, the volume tables, the level table
            z = np.load(OPT)
            assert len(z["M"]) == 65536
            keep = self.M.copy()
            self.M[:] = z["M"]
            self.M[SIL:SIL + 256] = 32
            fixed = np.ones(65536, bool)
            for si in list(self.info.values()) + list(self.binfo.values()) + [self.copy]:
                fixed[si["base"]:si["base"] + si["n"]] = False
            assert (self.M[fixed] == keep[fixed]).all(), "%s is not for this layout of the samples" % OPT
            self.bmem = bytearray(self.M[self.sym["SMPB"]:self.sym["SMPB"] + len(self.bmem)].tobytes())
            self.memb = self.M[MAIN0:MAIN1].tobytes()
            self.gap = self.M[MAIN0 - len(self.gap):MAIN0].tobytes()
            self.opttab = z["TAB"]
            self.tabdata[0] = self.opttab[0].astype(np.uint8)
            self.LT = z["LT"].astype(int)
        self.limit = 250
        if LOG:                                     # the read log (lpopt.py)
            nf = len(self.lev)
            self.alog = np.zeros((nf, 4), np.int32)
            self.tlog = np.full((nf, 4), -1, np.int8)
            self.heldf = np.zeros(nf, np.int8)
            self.svcf = np.zeros(nf, np.int8)
            self.chlog = np.full((nf, 4), -1, np.int8)
        self.mode = "B"
        self.V = self.Vm["B"]
        self.conf = []

    def silpage(self, v):
        return self.SILB >> 8 if v == BV else SIL >> 8

    @property
    def md(self):
        return self.pl.modes[self.mode]

    def emit(self, kind, *args):
        lpt2.Compiler.emit(self, self.mode + kind, *args)

    def turn(self, final=False):
        if final or len(self.banks[-1]) == self.npages:
            for n in ("RSA", "RSB", "RSC"):
                self.put([self.mode + n])
            rec = [self.mode + "BANK", 0, 0]
            self.recs.append((len(self.banks) - 1, 0, 253, rec))
            self.stats["BANK"] = self.stats.get("BANK", 0) + 1
            self.held()
            if not final:
                self.banks.append([bytearray()])
        else:
            for n in ("NXA", "NXB", "NXC"):
                self.put([self.mode + n])
            self.banks[-1].append(bytearray())

    def stv(self, v, st):
        cin = self.md.cin[v]
        assert 0 < st <= 255 + cin, (self.mode, v, st)
        return st - cin

    def restore(self):
        """The song's start: every state byte of both modes (the second pass must start as the first did)."""
        for m in ("B", "A"):
            self.mode, self.V = m, self.Vm[m]
            self.emit("JV", self.jv)
            for c in range(4):
                v = self.V[c]
                self.ptr(c, v["lo"], v["hi"])
                if c != self.md.fix:
                    self.emit("ST%d" % c, self.stv(c, v["st"]))
                    self.emit("FR%d" % c, v["fr"])
            for c in self.md.tab:
                self.settab(c, self.vtm[m][c], force=True)

    def settab(self, v, k, force=False):
        if k != self.vtm[self.mode][v] or force:
            a = self.taddr(k)
            self.emit("VLO%d" % v, a & 255)
            self.emit("VHI%d" % v, a >> 8)
            self.vtm[self.mode][v] = k

    def start(self, v, nt, lo, hi):
        V, md = self.V[v], self.md
        if V["lo"] != lo:
            self.emit("LO%d" % v, lo)
            V["lo"] = lo
        if V["hi"] != hi:
            self.emit("HI%d" % v, hi)
            V["hi"] = hi
        V.update(ch=nt["c"], pend=False, pre=False)
        nt["voice"] = v
        self.pclose(v)
        self.pseg[v] = (nt, self.f)
        if v == md.fix:
            assert nt["step"] == 256
        else:
            st = min(nt["step"], 255 + md.cin[v])
            if st != nt["step"]:
                self.stats["flat"] = self.stats.get("flat", 0) + 1
            if st != V["st"]:
                self.emit("ST%d" % v, self.stv(v, st))
                V["st"] = st
        if v in md.tab:
            self.voltab(nt)

    def voltab(self, nt):
        self.settab(nt["voice"], self.table(self.sg["vols"][nt["vix"]] if nt["needs"] else nt["nat"], nt["nat"]))

    def free(self, vs, prefer=None):
        fr = [v for v in vs if self.V[v]["ch"] is None]
        return prefer if prefer in fr else (fr[0] if fr else None)

    def choose(self, nt, v, prev=None):
        """The voice for note nt (volume v now) in this mode, or None; may move a note that needs no table."""
        md = self.md
        if nt["c"] == 0:
            return BV
        drum = nt["s"] in DRUMS
        main = [c for c in range(4) if c != BV and c != md.fix]
        tabv = [c for c in main if c in md.tab]
        plain = [c for c in main if c not in md.tab]
        exact = lambda vs: [c for c in vs if md.cin[c]] if drum else vs       # (a drum wants a voice whose add has a carry in)
        if drum and md.fix is not None and self.V[md.fix]["ch"] is None:
            return md.fix
        if nt["needs"]:
            w = self.free(exact(tabv), prev)
            if w is None:
                w = self.free(tabv, prev)
            if w is not None:
                return w
            o = [t for t in tabv if not self.note_of(t)["needs"]]
            o.sort(key=lambda t: self.note_of(t)["s"] in DRUMS)
            if o and self.free(plain) is not None:
                ot, V = self.note_of(o[0]), self.V[o[0]]
                V["ch"] = None
                self.start(self.free(plain), ot, V["lo"], V["hi"])
                self.stats["moved"] = self.stats.get("moved", 0) + 1
                return o[0]
            if nt["s"] == 3 and nt.get("life", [0])[-1] == COPYV and nt["life"][0] == COPYA and self.free(plain) is not None:
                # the third note of a pad chord that settles at volume 48: the pre-scaled copy of the loop, on the plain voice
                nt.update(copy=True, step=int(round(nt["ex"] * self.copy["rate"] * nt["corr"])), needs=False)
                nt["ex"] *= self.copy["rate"]
                self.stats["copy"] = self.stats.get("copy", 0) + 1
                return self.free(plain)
            if v >= nt["thr"] and self.free(plain) is not None:
                self.stats["loud"] = self.stats.get("loud", 0) + 1
                return self.free(plain)
            if FADER and nt["s"] == 3 and nt["life"][:len(FADE)] == FADE and abs(nt["ex"] / (lprt.PAULA / FADEP * self.sg["smp"][3]["ratio"] / self.sg["FM"] * 256) - 1) < 1e-6:
                nt["defer"] = True                  # (row(): it starts on the fade's copy when its volume first rises)
                return None
            self.stats["muted"] = self.stats.get("muted", 0) + 1
            return None
        if drum:
            w = self.free(exact(tabv), prev)
            if w is None and self.free(plain) is not None:
                o = [t for t in tabv if not self.note_of(t)["needs"] and self.note_of(t)["s"] not in DRUMS]
                if o:
                    ot, V = self.note_of(o[0]), self.V[o[0]]
                    V["ch"] = None
                    self.start(self.free(plain), ot, V["lo"], V["hi"])
                    self.stats["moved"] = self.stats.get("moved", 0) + 1
                    return o[0]
            return w if w is not None else self.free(main)
        w = self.free(plain, prev)
        return w if w is not None else self.free(tabv, prev)

    # ---- pitch: the held frames in each note's life
    # A lone held frame (a page step, a volume change) comes every few ms and lowers the pitch of everything sounding.
    # A RUN of them (a row's note starts) is a stall of a millisecond or two: a jump in phase, not a change of pitch,
    # so only runs shorter than BURST count towards a note's pitch.
    BURST = 4

    def held(self):
        self.hfr.append(self.f)
        super().held()

    def pclose(self, v):
        if v in self.pseg:
            nt, f0 = self.pseg.pop(v)
            self.plife.setdefault(nt["key"], [[], nt])[0].append((f0, self.f))

    def silence(self, v):
        self.pclose(v)
        super().silence(v)

    def pitchmap(self):
        """{note: the factor its step wants}, and the pitch errors of this pass (cents, weighted by length x volume)."""
        for v in list(self.pseg):
            self.pclose(v)
        hf = np.array(self.hfr, np.int64)
        brk = np.flatnonzero(np.diff(hf) != 1) + 1
        runs = np.split(hf, brk)
        lone = np.zeros(self.f + 2)
        for r in runs:
            if len(r) < self.BURST:
                lone[r] = 1
        self.lone = lone
        cl = np.concatenate([[0], np.cumsum(lone)])
        out, c, w, self.perr = {}, [], [], []
        for (r, ch), (segs, nt) in self.plife.items():
            n = sum(b - a for a, b in segs)
            h = sum(cl[b] - cl[a] for a, b in segs)
            if n < 100:
                continue
            out["%d,%d" % (r, ch)] = 1.0 / (1.0 - h / n)
            st = 256 if nt["step"] >= 256 else nt["step"]
            e = 1200 * np.log2(st * (1 - h / n) / nt["ex"])
            c.append(e)
            w.append(n * max(nt["life"]) * (nt["s"] not in DRUMS))
            self.perr.append((r, ch, nt["s"], st, nt["ex"], h / n, n, max(nt["life"]), e, segs[0][0]))
        c, w = np.array(c), np.array(w, float)
        o = np.argsort(c)
        cw = np.cumsum(w[o]) / w.sum()
        q = lambda p: c[o][min(np.searchsorted(cw, p), len(c) - 1)]
        per = {}
        for p in self.perr:
            if p[2] not in DRUMS and p[6] * p[7] > 0:
                per.setdefault(p[2], []).append((p[8], p[6] * p[7]))
        self.pline2 = "   by sample (rms, share of note time): " + ", ".join("%d: %.1f (%.0f%%)" % (
            k, np.sqrt(np.average([x[0] ** 2 for x in v], weights=[x[1] for x in v])), 100 * sum(x[1] for x in v) / w.sum()) for k, v in sorted(per.items()))
        return out, "tonal notes' pitch between stalls, cents: mean %+.1f, rms %.1f, 5%% %+.1f, 95%% %+.1f, worst %+.1f; lone held frames %.2f%%, in stalls %.2f%%" % (
            np.average(c, weights=w), np.sqrt(np.average(c ** 2, weights=w)), q(0.05), q(0.95), c[w > 0][np.argmax(np.abs(c[w > 0]))],
            100 * lone.sum() / self.f, 100 * (len(hf) - lone.sum()) / self.f)

    def switch(self, m):
        """To mode m: its JV record first (the held frames are then its own), then the sounding notes onto its voices."""
        old = [(nt, dict(self.V[nt["voice"]])) for nt in self.ch if nt is not None and nt["voice"] is not None]
        for nt, _ in old:
            self.V[nt["voice"]]["ch"] = None
            nt["voice"] = None
        if len(self.banks[-1][-1]) + 3 > self.limit:
            self.turn()                         # (a page or bank turn is the old mode's business: before the JV record)
        self.mode, self.V = m, self.Vm[m]
        self.stats["switch"] = self.stats.get("switch", 0) + 1
        self.emit("JV", self.jv)
        for nt, ov in sorted(old, key=lambda x: (x[0]["s"] not in DRUMS, x[0]["c"])):
            w = self.choose(nt, self.sg["vols"][nt["vix"]])
            if w is None:
                self.ch[nt["c"]] = None
                continue
            self.start(w, nt, ov["lo"], ov["hi"])
        for v in range(4):
            if self.V[v]["ch"] is None:
                self.silence(v)

    def row(self, r):
        prev, notes = {}, []
        for c, n, v in self.rows[r]:
            nt = self.ch[c]
            if n is None:
                if nt is None:
                    continue
                nt["vix"] = self.vix[v]
                if v == 0:
                    self.drop(c)
                elif nt["voice"] is not None and nt["voice"] in self.md.tab:
                    self.voltab(nt)
                elif nt["voice"] is None and nt.get("defer") and self.free([q for q in range(4) if q != BV and q != self.md.fix and q not in self.md.tab]) is not None:
                    nt.pop("defer")
                    w = self.free([q for q in range(4) if q != BV and q != self.md.fix and q not in self.md.tab])
                    nt.update(copy="B", step=int(round(nt["ex"] * self.copyb["rate"] * nt["corr"])), needs=False)
                    nt["ex"] *= self.copyb["rate"]
                    self.start(w, nt, self.copyb["base"] & 255, self.copyb["base"] >> 8)
                    self.stats["fade"] = self.stats.get("fade", 0) + 1
                elif nt["voice"] is None and v >= LATE:
                    # a note that had no table when it began joins at its stored volume once its fade is near it
                    md = self.md
                    w = self.free([q for q in range(4) if q != BV and q != md.fix and q not in md.tab])
                    if w is not None:
                        a0 = self.sinfo(nt)["base"] + (nt["off"] >> 8)
                        self.start(w, nt, a0 & 255, a0 >> 8)
                        self.stats["late"] = self.stats.get("late", 0) + 1
            elif n < 0:
                self.drop(c)
            elif max(self.life[(r, c)]) == 0:
                # a note that is silent for its whole life (the tune uses these to cut a channel): it only ends what was there
                if nt is not None:
                    self.drop(c)
                self.ch[c] = None
                self.stats["silent"] = self.stats.get("silent", 0) + 1
            else:
                prev[c] = nt["voice"] if nt else None
                self.drop(c, quiet=True)
                notes.append((c, n, v))
        # which mode the row needs: all of channels 1-3 tonal -> A; a drum there -> B; else as it is
        kind = {}
        for c in (1, 2, 3):
            if self.ch[c] is not None:
                kind[c] = self.ch[c]["s"] in DRUMS
        for c, n, v in notes:
            if c:
                kind[c] = self.sg["notes"][n][0] in DRUMS
        tonal = sum(1 for d in kind.values() if not d)
        want = "A" if tonal == 3 else ("B" if any(kind.values()) else self.mode)
        if want != self.mode:
            self.switch(want)
            prev = {}
        for c, n, v in notes:
            s, p, _ = self.sg["notes"][n]
            nat = NATIVE.get(s, 64)
            life = self.life[(r, c)]
            nt = dict(c=c, s=s, n=n, nat=nat, vix=self.vix[v], step=lprt.step16(self.sg, self.C, s, p), voice=None, off=0,
                      needs=any(x != nat for x in life if x > 0) or life[0] == 0, thr=Opt.mute_drum if s in DRUMS else Opt.mute_tonal, life=life)
            nt["step0"] = nt["step"]
            nt["key"] = (r, c)
            nt["ex"] = lprt.PAULA / p * self.sg["smp"][s]["ratio"] / self.sg["FM"] * 256
            nt["corr"] = self.pmap.get("%d,%d" % (r, c), PITCH)
            if nt["step"] < 256 and nt["corr"] != 1.0:
                nt["step"] = min(255, int(round(nt["ex"] * nt["corr"])))
            self.ch[c] = nt
            n0 = (self.stats.get("loud", 0), self.stats.get("muted", 0))
            w = self.choose(nt, v, prev.get(c))
            if (self.stats.get("loud", 0), self.stats.get("muted", 0)) != n0:
                self.conf.append((r, c, s, v, self.mode))
            if w is not None:
                base = self.sinfo(nt)["base"]
                self.start(w, nt, base & 255, base >> 8)
        for v in range(4):
            if self.V[v]["ch"] is None:
                self.silence(v)

    def mix(self, f, N, b):
        md = self.md
        if getattr(self, "alog", None) is not None:
            for c in md.tab:
                self.tlog[f:f + N, c] = self.tabs[self.vtm[self.mode][c]]
            self.svcf[f + N - 1] = 1 + "AB".index(self.mode)        # (a service is entered after this frame, in this mode)
        S = np.ones(N, np.int64)
        for c in range(4):
            S = S + (self.tabdata[self.tabs[self.vtm[self.mode][c]]][b[c]] if c in md.tab else b[c])
        assert S.max() <= 253
        self.lev[f:f + N] = self.LT[(S - 1) // 2]
        self.jv = int(S[-1])
        self.f += N
        self.hold = int(self.lev[self.f - 1])
        if self.hold in md.slip:
            self.lev[self.f - 1] += 1

    def images(self, code):
        code0, code1 = code
        sym, pl = self.sym, self.pl
        m = bytearray(code1)
        for md in MODES:
            for nm, off in (("V" + md, 0), ("HM", 256), ("HL" + md, 512)):
                o = sym["VTAB" + md] - 0x8000 + off
                for k in range(125):
                    a = sym[nm][self.LT[k]]
                    m[o + 2 * k + 1:o + 2 * k + 3] = bytes([a & 255, a >> 8])
        for k, t in self.tabs.items():
            a = self.taddr(k) - 0x8000
            for i in range(0, 64, 2):
                m[a + i] = self.tabdata[t][i]
        m += bytes(self.bmem)
        assert len(m) <= 0x4000, "the mixer's bank: %d bytes" % len(m)
        m += bytes(0x4000 - len(m))
        s0 = sym["STRM0S"] - 0x8000
        op = {n: (sym["HTAB"] & 255) + 2 * i for i, n in enumerate(pl.KINDS)}
        imgs = [bytearray(code0[:s0]) + bytearray(0x4000 - s0) for _ in self.banks]
        for b, pg, pos, rec in self.recs:
            by = bytes([op[rec[0]]] + [int(x) & 255 for x in rec[1:]])
            assert len(by) == self.rlen(rec[0]), rec
            a = s0 + 256 * pg + pos
            imgs[b][a:a + len(by)] = by
        return [m] + imgs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=0)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--flag", type=int, default=0)
    ap.add_argument("--score", action="store_true")
    ap.add_argument("--wav", action="store_true")
    ap.add_argument("--plain", action="store_true", help="the samples and tables as computed, not lpopt.py's")
    a = ap.parse_args()
    global OPT, LOG
    OPT = None if a.plain else os.environ.get("LPT_OPT") or (OPTFILE if os.path.exists(OPTFILE) else None)
    if a.plain and not os.environ.get("LPT_PRE"):
        lpt.Opt.pre = 2.0                   # (the computed samples at gain 2: at 3, without the optimiser, they clip too much)
    LOG = bool(os.environ.get("LPT_LOG"))
    print("stored bytes: %s" % ("optimised (%s)" % os.path.relpath(OPT, ROOT) if OPT else "as computed"))
    os.makedirs(OUT, exist_ok=True)
    tf = os.path.join(OUT, "trim.json")
    dly = lpt.trim("lpt3")
    pl = Player()
    code, sym = assemble(pl, dly)
    print("mixer's bank code and tables %d bytes; in every bank %d; held frames enter at %d with %d cycles spare; levels that play one up when a service starts: %s" % (
        len(code[1]), sym["STRM0S"] - 0x8000, pl.TH, pl.spare, {m: sorted(md.slip) for m, md in pl.modes.items()}))
    cp = Compiler(pl, sym, a.rows or None)
    pm, line = cp.pitchmap()
    print(line)
    print(cp.pline2)
    if os.environ.get("LPT_PMAP") and not os.environ.get("LPT_PMAP_KEEP"):
        json.dump(pm, open(PMAP, "w"))
    nb = sum(sum(len(p) for p in b) for b in cp.banks)
    held = len(cp.recs)
    secs = cp.nf * F / 2e6
    print("samples: main RAM %d bytes of %d, the mixer's bank %d of %d; %d frames (%.1f s), %d held (%.0f a second); %d records, %d bytes in %d stream banks (%d pages each)" % (
        cp.used, MAIN1 - MAIN0, cp.used2, 0xC000 - sym["SMPB"], cp.nf, secs, held, held / secs, len(cp.recs), nb, len(cp.banks), cp.npages))
    print("records:", cp.stats)
    name = "lpt3%s%s%s.ssd" % ("" if OPT else "-plain", "-f1" if a.flag else "", "-r%d" % a.rows if a.rows else "")
    for attempt in range(6):
        code, s2 = assemble(pl, dly)
        assert all(s2[k] == sym[k] for k in sym if k not in ("MF",) and not isinstance(sym[k], list) or k in ("HM",)), "symbols moved"
        path, nimg = lpt2.disc(cp, code, s2, a.flag, name)
        if not a.check:
            break
        t7, v7 = lpt.emulate(path, 50 + 5 * nimg + int(1.3 * secs))
        i = np.flatnonzero(v7 == OFF)
        i = i[i + 1 < len(v7)]
        if len(i) < 1000:
            sys.exit("emulator: only %d trips" % len(i))
        toff, trip = t7[i], t7[i + 1] - t7[i]
        ph, want = int(toff[0] % 64), (21 + 32 * a.flag) % 64
        if ph != want:
            d = (want - ph) % 64
            assert d % 2 == 0, ph
            dly += d // 2
            print("   trim: first trip at %d mod 64, want %d: %d more NOPs" % (ph, want, d // 2))
            continue
        json.dump({"dly": dly}, open(tf, "w"))
        got = (trip - 12) // 2
        odd = ((trip - 12) % 2 != 0) | (v7[i + 1] != ON)
        n = min(len(got), cp.nf)
        gap = np.diff(toff)
        bad = np.flatnonzero((got[:n] != cp.lev[:n]) | odd[:n])
        bg = np.flatnonzero(gap[:n - 1] != F)
        print("   clkh: %d trips (%.1f s) of the pass's %d; first at %d mod 64; not %d cycles after the one before: %d; wrong level: %d" % (
            n, n * F / 2e6, cp.nf, ph, F, len(bg), len(bad)))
        for b in bad[:6]:
            print("      frame %d: trip %d cycles (level %d), model level %d" % (b, trip[b], got[b], cp.lev[b]))
        for b in bg[:6]:
            print("      frame %d -> %d: gap %d" % (b, b + 1, gap[b]))
        if len(got) > cp.nf + 20000:
            m = min(len(got) - cp.nf, cp.nf) - cp.f0
            b2 = int((got[cp.nf + cp.f0:cp.nf + cp.f0 + m] != cp.lev[cp.f0:cp.f0 + m]).sum())
            g2 = int((gap[cp.nf:cp.nf + m] != F).sum())
            print("   second pass: %d frames, wrong level %d, wrong spacing %d" % (m, b2, g2))
        print("   RESULT: %s" % ("every trip matches the model" if not len(bad) and not len(bg) and n == cp.nf else "MISMATCH or short"))
        break
    print("disc: %s (%d banks)" % (path, nimg))
    if not a.rows and OPT and os.path.abspath(OPT) == os.path.abspath(OPTFILE):       # the whole song as shipped: the disc in the repository's root
        import shutil
        shutil.copyfile(path, os.path.join(ROOT, "electron-lost-patrol-lpt3%s.ssd" % ("-f1" if a.flag else "")))
        print("wrote electron-lost-patrol-lpt3%s.ssd" % ("-f1" if a.flag else ""))
    if a.score:
        print("model score, 40-70 s:", lpt.score(cp, 40.0, 30.0))
    if a.wav:
        lpt.wav(cp, os.path.join(ROOT, "previews", "lost-patrol-lpt3-sim.wav"), 30.0, 75.0)
    return cp


if __name__ == "__main__":
    main()

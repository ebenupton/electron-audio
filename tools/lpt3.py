#!/usr/bin/env python3
"""The player: generates its 6502, compiles the tune's song, writes the disc
and checks it.

The player mixes four voices every 128 cycles and makes one trip a frame on
the ULA's carrier.  It has the frames its tune names (tunes.py: frames):

  A   the ordinary frame: four variable-rate voices, volume tables on voices
      2 and 3
  B   the drum frame: voices 0, 1 and 3 variable-rate, voice 2 at exactly
      one sample a frame (an INC), volume tables on voices 0, 2 and 3

Lost Patrol's player has both and its song switches between them; Woodland's
has A alone.  Each is a common block and fifteen variants, from the frame
search's results (framesearch.py, data/frames).  Around them this file
generates:

  the event's way out   when the frame counter runs out the variant finishes
                        its work and goes to svc: page the stream bank in,
                        read a record, jump to its handler
  the handlers          one for each kind of record in each frame.  The first
                        half runs in the stream bank (move the stream on,
                        page the mixer's bank back); the second half is at
                        the same address in the mixer's bank (apply the
                        record, begin the trip, pick the held variant).  So
                        the source is assembled twice: IMG = 0 for the stream
                        banks, 1 for the mixer's
  the held variants     end the trip at the level being held: HM if another
                        record follows, HL (one for each frame) if the frame
                        goes on

The song's side is compiler.py; the start code, the disc and the emulator run
are in common.py.

  lpt3.py                  the disc: electron-<tune>.ssd
  lpt3.py --tune NAME      the tune, lost-patrol or woodland (default: $TUNE,
                           else lost-patrol); goes with any of the others
  lpt3.py --no-install     the disc built and left in build/lpt3
  lpt3.py --no-picker      without the pips: the player starts by itself, on
                           tick 0 (or, with --flag 1, tick 1)
  lpt3.py --no-picker --check     ... run in the emulator: every trip
                           against the model, and the trim measured
  lpt3.py --check-picker   the disc in the emulator, SPACE pressed after
                           each set of pips in turn
  lpt3.py --wav            the model's output: previews/<tune>.wav
  lpt3.py --rows N         only the first N rows of the song (a quick test)
  lpt3.py --pmap FILE      the pitch map from FILE, which is then rewritten
                           with this pass's measurements
  lpt3.py --listing 7      each frame's code with cycle counts
  lpt3.py --variants       every variant of each frame, one line each

Only a build with the picker, of the whole song, without --pmap and without
--no-install writes the disc in the repository's root; every build leaves its
disc in build/lpt3.
"""
import argparse, json, os, re, shutil, subprocess, sys
import numpy as np

import framesearch as G
import common, compiler
from common import ROOT, OUT, BEEBASM, Seq, ON, OFF, NL, F, SIL, BV, FRAMES
import tunes
from tunes import CFG

MANGLE = re.compile(r"\b(common|ctail|jv|f[0-3]|fr[0-3]|st[0-3]|v[0-3]|frc3|stc3|(?:nc|bk)[0-3]_\w+|S_[vxs]\d+|V\d+|HL\d+|VTABL|VTABM|VTAB)\b")


def mangle(lines, m):
    """A frame's labels made its own: the frame's letter on the end."""
    return [MANGLE.sub(lambda g: g.group(1) + m, l) for l in lines]


class Frame:
    """A frame, from its search result: the code of its common block and variants, and of its records' handlers."""

    def __init__(self, name):
        self.name = name
        cfg = FRAMES[name]
        self.tab, self.fix = cfg["tab"], cfg["fix"]
        fr = json.load(open(os.path.join(common.DATA, "frames", cfg["frame"])))
        it = {i.name: i for i in G.items(self.tab, fast=(BV,), fix=self.fix)}
        it.update({i.name: i for i in G.items(self.tab, cells=True, fast=(BV,), fix=self.fix) if i.name in ("p3l", "p3a", "p3b", "p3c")})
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
        cy, self.cin = None, {}                # cin: the carry each voice's fraction add meets (1 after a pointer step, 0 after the sum's adds)
        for x in seq + seq:
            if x.kind in ("pa", "pa2"):
                self.cin[x.c] = cy
                cy = None
            elif x.kind == "pc":
                cy = 1
            elif x.kind == "sum" and "ADC" in x.asm[0]:
                cy = 0
        assert all(v in (0, 1) for v in self.cin.values()) and self.cin[BV] == 1, self.cin
        # the records (compiler.py).  NOPL, a one-byte wait of 255 frames, is sent only for a tune with short_wait;
        # every player has its handler.  SETP, CALL and ENT are in a player whose stream is in blocks.
        self.kinds = (["PAGE%d" % c for c in range(4)] + ["NOPW", "NOPL"] + ["LO%d" % c for c in range(4)] + ["HI%d" % c for c in range(4)]
                      + ["FR%d" % c for c in self.var] + ["ST%d" % c for c in self.var]
                      + ["VLO%d" % c for c in self.tab] + ["VHI%d" % c for c in self.tab] + ["JV", "NXA", "NXB", "NXC", "RSA", "RSB", "RSC", "BANK"]
                      + (["SETP", "CALL", "ENT"] if common.BLOCKS else []))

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

    def run(self, q, order, ws, tag, label=None):
        """The items of order as code in q, with the writes ws; label: put where the common block's write begins.
        Returns the cycles the last write is late (see Seq.write)."""
        wi, late = 0, 0
        for it in order:
            if it == "W":
                if label:
                    gap = ws[wi][0] - 3 - q.t
                    q.pad(gap - (gap & 1))
                    q.L.append(label)
                    q.tlabel = q.t
                late += q.write(ws[wi][0] + late)
                wi += 1
            else:
                self.item(q, it, tag)
        assert wi == len(ws)
        return late

    def build(self):
        """Sets common (the common block's lines), lev ({level: its variant's lines, the code that finishes the
        frame when an event is due, the pointer steps' stubs, its writes}), ends (when that code ends) and slip
        (the levels that play one up in the frame that leaves for an event: the BEQ taken costs a cycle, and
        there the write comes straight after it)."""
        tc, te = self.tc, self.te
        self.stubs, self.slip = [], set()
        wsC = [w for w in G.writes(0, tc, tc + F) if w in G.writes(NL - 1, tc, tc + F)][:1]
        q = Seq(tc)
        self.run(q, self.corder, wsC, "c", ".ctail")
        assert q.t == te - 5, (q.t, te)
        self.tct, self.Wc = q.tlabel, wsC[0][0]
        self.common = self.stubs + [".common"] + q.L + [".jv JMP (VTAB + 129)"]
        self.lev, self.ends, self.seqs = {}, {}, {"common": q}
        for j in range(NL):
            self.stubs = []
            order = self.vorders[j]
            ws = G.writes(j, te - 3, tc + F - 3)
            q = Seq(te)
            self.run(q, order, ws, "v%d" % j)
            q.padto(tc + F - 3)
            V = [".V%d" % j] + q.L + ["    JMP common"] + self.stubs
            self.seqs[j] = q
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
                self.seqs[j] = q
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
        tgt.update(JV="jv + 1", BANK="sbank", CALL="sbank", SETP="pcell")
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
        elif nm == "ENT":               # a block's bank entered: the readers to the page the order's record left in pcell
            s.op("LDA pcell", "FFS"); s.op("STA r0 + 2", "FFFF"); s.op("STA r1 + 2", "FFFF"); s.op("STA r2 + 2", "FFFF"); s.op("LDX #0", "FF")
        elif nm == "BANK":
            s.op("LDX #0", "FF"); s.op("STX si", "FFFF")
            m.append(("STY sbank", "FFFF"))
        else:
            s.op("INX", "FF"); s.op("INX", "FF"); s.op("INX", "FF"); s.op("STX si", "FFFF"); s.op("TAX", "FF")
            m.append(("STY %s" % tgt[nm], "FFS" if tgt[nm] == "pcell" else "FFFF"))
        return s, m


class Player:
    """The tune's frames, the held frames and the records' handlers, as one source for the mixer's bank and the
    stream banks."""

    def __init__(self):
        self.frames = {m: Frame(m) for m in FRAMES}
        for md in self.frames.values():
            md.build()
        a = self.frames["A"]
        assert all((a.tc, a.te, a.Wc, a.tct) == (b.tc, b.te, b.Wc, b.tct) for b in self.frames.values()), "the frames' fixed times differ"
        self.tc, self.te = a.tc, a.te
        self.KINDS = [m + k for m in FRAMES for k in self.frames[m].kinds]

    def source(self, dly, sizes=None):
        tc, te = self.tc, self.te
        A = self.frames["A"]
        ends = [e for md in self.frames.values() for e in md.ends.values()]
        onend = [G.writes(j, te - 3, tc + F - 3)[0][0] + 2 for j in range(NL)]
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
        for m, md in self.frames.items():
            for k in md.kinds:
                parts[m + k] = md.handler(k, t0)
        LONG = ("ENT",)                 # (a first half that runs into the second's time: it has no second-half work)
        ts = max(sq.t for k, (sq, _) in parts.items() if k[1:] not in LONG)
        while any(ts - sq.t == 1 for k, (sq, _) in parts.items() if k[1:] not in LONG):
            ts += 1
        ref = Seq(ts)
        ref.op("LDA #0", "FF"); ref.op("STA ULA_PG", "FFFS")
        T6 = ref.t + 6
        halves, spare = {}, []
        for nm in self.KINDS:
            sq, mm = parts[nm]
            m = nm[0]
            if sq.t <= ts:
                sq.padto(ts)
            else:
                assert nm[1:] in LONG and not mm, nm
            sq.op("LDA #0", "FF")
            sq.op("STA ULA_PG", "FFFS")
            q = Seq(sq.t)
            for a_, c_ in mm:
                q.op(a_, c_)
            q.padto(T6)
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
        for j in range(NL):
            W = G.writes(j, te - 3, tc + F - 3)[0][0]
            q = Seq(te)
            q.write(W)
            q.padto(TH - 3)
            mb.append([".HM%d" % j] + q.L + ["    JMP svc"])
        for m, md in self.frames.items():
            for j in range(NL):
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
        S = ["\\ LPT3 player (generated by tools/lpt3.py)", "ULA_PG = &FE05 : ULA_CT = &FE06 : ULA_MC = &FE07", "ON = &32 : OFF = &36", "pcell = &80",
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
        for m in FRAMES:
            S += [".frc3%s EQUB 0" % m, ".stc3%s EQUB 128" % m]
        S += ["ALIGN &100", ".STRM0S"]
        ini = [".init", "    SEI", "    LDA #ON : STA ULA_MC", "    LDY #0 : STY ULA_CT", "    LDY &7E : BEQ i0"]
        ini += ["    NOP"] * 15 + ["    JMP i0", ".i0", "    ASSERT HI(i0) = HI(init)"] + ["    NOP"] * dly + ["    JMP svc"]
        blocks = [mangle(getattr(self.frames[m], "top", []) + self.frames[m].common, m) for m in FRAMES] + mb + [ini]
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
        for m in FRAMES:
            S += [".VTAB%s" % m, "    SKIP 256", ".VTABM%s" % m, "    SKIP 256", ".VTABL%s" % m, "    SKIP 256"]
        S += [".VOL", "    SKIP 512", ".SMPB"]
        S += ['PRINT "LPSYM", "VOL", ~VOL, "STRM0S", ~STRM0S, "SMPB", ~SMPB, "HTAB", ~HTAB, "sbank", ~sbank, "hend", ~hend, '
              + ", ".join('"VTAB%s", ~VTAB%s' % (m, m) for m in FRAMES)]
        S += ['PRINT "LPHM", ' + ", ".join("~HM%d" % j for j in range(NL))]
        for m in FRAMES:
            for nm in ("V", "HL"):
                S += ['PRINT "LP%s%s", ' % (nm, m) + ", ".join("~%s%d%s" % (nm, j, m) for j in range(NL))]
        if not sizes:
            for lab, n in (("hM%d - hS%d", nh), ("hE%d - hM%d", nh)):
                for i in range(0, n, 12):
                    S += ['PRINT "LPU", ' + ", ".join("~(%s)" % (lab % (k, k)) for k in range(i, min(i + 12, n)))]
        else:
            S += ['PRINT "LPU", 0']
        for i in range(0, len(blocks), 12):
            S += ['PRINT "LPB", ' + ", ".join("~(BE%d - BS%d)" % (k, k) for k in range(i, min(i + 12, len(blocks))))]
        S += ['IF IMG = 0', 'SAVE "build/lpt3/code0.bin", &8000, SMPB', 'ELSE', 'SAVE "build/lpt3/code1.bin", &8000, SMPB', 'ENDIF']
        return "\n".join(S)


def assemble(pl, dly):
    """The player assembled with dly NOPs before its first frame: ((the stream banks' code, the mixer's), symbols).
    A first pass measures every block; the second packs the blocks into pages and overlays the handlers' halves."""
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
            sizes = hx("LPU") + hx("LPB")
    line = [l for l in txt.splitlines() if l.startswith("LPSYM")][0]
    sym = {k: int(v, 16) for k, v in re.findall(r"([A-Za-z0-9]+)&([0-9A-F]+)", line[5:])}
    sym["HM"] = hx("LPHM")
    for m in FRAMES:
        sym["V" + m], sym["HL" + m] = hx("LPV" + m), hx("LPHL" + m)
    sym["MF"] = list(pl.mfaddr)
    rd = lambda n: open(os.path.join(OUT, n), "rb").read()
    return (rd("code0.bin"), rd("code1.bin")), sym


# ------------------------------------------------------------------ the build and its checks
def compile_song(nrows=None, **kw):
    """The player assembled and the song compiled: (player, symbols, compiler).  kw: compiler.Compiler's."""
    os.makedirs(OUT, exist_ok=True)
    pl = Player()
    code, sym = assemble(pl, common.trim())
    return pl, sym, compiler.Compiler(pl, sym, nrows, **kw)


def listing(pl, level):
    """Each frame's common block and one variant, each instruction with the cycle it starts at (the generator's
    labels for the pointer steps' ways back left out)."""
    for m, md in pl.frames.items():
        for nm, q, end in ((".common", md.seqs["common"], ".jv JMP (VTAB + sum)"), (".V%d" % level, md.seqs[level], "    JMP common")):
            lines, end = [nm] + q.L, end if q.t < pl.tc + F else None
            for i, l in enumerate(mangle(lines + ([end] if end else []), m)):
                t = q.at.get(i - 1, q.t if end and i == len(lines) else None)
                if l.strip().startswith(("ASSERT", ".bk")):
                    continue
                print("%5s  %s" % ("" if t is None else t, l.replace("    ", "      ", 1) if l.startswith(" ") else l))
        print()


def variants(pl):
    """Every variant of each frame on one line, in the order it runs.  BCC/INC is the eight-cycle pointer step."""
    for m, md in pl.frames.items():
        print("%s frame" % ("ordinary" if m == "A" else "drum"))
        for v in range(NL):
            out = []
            for l in md.seqs[v].L:
                l = re.sub(r"([a-z0-9])%s\b" % m, r"\1", l.strip()).replace(" + ", "+")
                if l.startswith(("ASSERT", ".bk")):
                    continue
                if l.startswith("BCC"):
                    out.append("BCC/")
                elif out and out[-1] == "BCC/":
                    out[-1] += l
                elif l.startswith("NOP :"):
                    out.append("NOP×%d" % l.count("NOP"))
                else:
                    out.append(l.split(" S_v")[0])
            print("V%-3d %s" % (v, " │ ".join(out)))
        print()


def trips(t7, v7, after=0):
    """The trips in the emulator's log from cycle after on: (the cycle each begins, its length, well-formed or not)."""
    i = np.flatnonzero((v7 == OFF) & (t7 > after))
    i = i[i + 1 < len(v7)]
    trip = t7[i + 1] - t7[i]
    return t7[i], trip, ((trip - 12) % 2 == 0) & (v7[i + 1] == ON)


def compare(cp, toff, trip, good):
    """The emulator's trips against the model's levels: (trips compared, the frames with a wrong level, the frames
    not 128 cycles after the one before)."""
    got = (trip - 12) // 2
    n = min(len(got), cp.nf)
    return n, np.flatnonzero((got[:n] != cp.lev[:n]) | ~good[:n]), np.flatnonzero(np.diff(toff)[:n - 1] != F)


def check(cp, path, nimg, flag, dly):
    """The disc with no picker, run for the song and a third of it again.  Returns True if every trip is the
    model's, or the trim to try if the first trip is at the wrong phase.  Where the tune goes round, the part of
    the second pass that the run reaches is compared with the first as well."""
    secs = cp.nf * F / 2e6
    toff, trip, good = trips(*common.emulate(path, 50 + 5 * nimg + int(1.3 * secs))[:2])
    if len(toff) < 1000:
        sys.exit("emulator: only %d trips" % len(toff))
    ph, want = int(toff[0] % 64), (21 + 32 * flag) % 64
    if ph != want:
        d = (want - ph) % 64
        assert d % 2 == 0, ph
        print("   trim: first trip at %d mod 64, want %d: %d more NOPs" % (ph, want, d // 2))
        return dly + d // 2
    open(common.TRIMOUT, "w").write(json.dumps({"dly": dly}) + "\n")
    n, bad, bg = compare(cp, toff, trip, good)
    print("   clkh: %d trips (%.1f s) of the pass's %d; first at %d mod 64; not %d cycles after the one before: %d; wrong level: %d" % (
        n, n * F / 2e6, cp.nf, ph, F, len(bg), len(bad)))
    for b in bad[:6]:
        print("      frame %d: trip %d cycles (level %d), model level %d" % (b, trip[b], (trip[b] - 12) // 2, cp.lev[b]))
    for b in bg[:6]:
        print("      frame %d -> %d: gap %d" % (b, b + 1, toff[b + 1] - toff[b]))
    if len(toff) > cp.nf + 20000:               # a build that goes round (src/loader.asm): the second pass, from its first normal frame
        m = min(len(toff) - cp.nf, cp.nf) - cp.f0
        b2 = int((((trip - 12) // 2)[cp.nf + cp.f0:cp.nf + cp.f0 + m] != cp.lev[cp.f0:cp.f0 + m]).sum())
        g2 = int((np.diff(toff)[cp.nf:cp.nf + m] != F).sum())
        print("   second pass: %d frames, wrong level %d, wrong spacing %d" % (m, b2, g2))
    print("   RESULT: %s" % ("every trip matches the model" if not len(bad) and not len(bg) and n == cp.nf else "MISMATCH or short"))
    return True


def check_picker(cp, path, nimg):
    """The disc with the picker.  A first run with no key finds the pips; then, for each of the two ticks, a run
    with SPACE pressed half-way through the pause after that tick's pips: the pips must be on that tick, the
    player must start on it, and every trip of the song must be the model's."""
    load = 50 + 5 * nimg
    t7, v7, w6 = common.emulate(path, load + 8)
    t = t7[v7 == OFF]
    if len(t) < 100:
        sys.exit("emulator: no pips")
    brk = np.flatnonzero(np.diff(t) > 100000)       # pips are 0.1 s apart or more
    p0, p1 = t[np.concatenate([[0], brk + 1])], t[np.concatenate([brk, [len(t) - 1]])]
    if len(p0) < 7:
        sys.exit("emulator: only %d pips in %d s" % (len(p0), load + 8))
    print("   pips begin at %s s" % ", ".join("%.2f" % (x / 2e6) for x in p0[:7]))
    # the pips are cuts in the carrier, so the carrier must be running before the first: &FE06 = 0 and sound mode
    # (without it they gate whatever tone the OS left in the divider, and both ticks sound alike)
    d6 = [v for c, v in w6 if c < p0[0]]
    m7 = [int(v) for c, v in zip(t7, v7) if c < p0[0]]
    ok = bool(d6) and d6[-1] == 0 and bool(m7) and m7[-1] == ON
    print("   before the first pip: &FE06 = %s, &FE07 = %s: %s" % ("&%02X" % d6[-1] if d6 else "unset", "&%02X" % m7[-1] if m7 else "unset", "the carrier is running" if ok else "NO CARRIER"))
    # within a pip every carrier period must start its cut at the same moment (on the wrong tick that start trims a
    # fixed slice off the high tick before it: if some periods had no cut, the wrong tick would sound as well)
    for a_, b_ in zip(p0[:6], p1[:6]):
        q = t[(t >= a_) & (t <= b_)]
        per = np.unique((q - a_) // 64)
        ok = ok and len(per) == per[-1] + 1 and set(((q - a_) % 64).tolist()) <= {0, 14}
    print("   every carrier period of every pip starts a cut at the same phase: %s" % ("yes" if ok else "NO"))
    for tick in (0, 1):
        pips = [int(x % 64) for x in p0[3 * tick:3 * tick + 3]]
        press = (p1[3 * tick + 2] + p0[3 * tick + 3]) / 2 / 2e6
        want = (21 + 32 * tick) % 64
        toff, trip, good = trips(*common.emulate(path, press + 5 + cp.nf * F / 2e6, press)[:2], int(press * 2e6))
        n, bad, bg = compare(cp, toff, trip, good)
        ph = int(toff[0] % 64) if len(toff) else -1
        print("   SPACE at %.2f s, after the pips at %s mod 64: the player's first trip at %.2f s, %d mod 64 (want %d); %d trips of %d; wrong level %d; wrong spacing %d" % (
            press, sorted(set(pips)), toff[0] / 2e6 if len(toff) else 0, ph, want, n, cp.nf, len(bad), len(bg)))
        ok = ok and pips == [want] * 3 and ph == want and n == cp.nf and not len(bad) and not len(bg)
    print("   RESULT: %s" % ("each choice starts the player on its tick and every trip matches the model" if ok else "MISMATCH"))


def main():
    ap = argparse.ArgumentParser(description="Builds a tune's disc and checks it in the emulator (see the top of this file).")
    tunes.argument(ap)
    ap.add_argument("--rows", type=int, default=0, help="only the first N rows of the song")
    ap.add_argument("--no-picker", action="store_true", help="no pips: the player starts by itself")
    ap.add_argument("--flag", type=int, default=0, choices=(0, 1), help="with --no-picker: the carrier tick the player cuts")
    ap.add_argument("--check", action="store_true", help="with --no-picker: run the disc in the emulator, every trip against the model")
    ap.add_argument("--check-picker", action="store_true", help="run the disc in the emulator, SPACE pressed after each set of pips in turn")
    ap.add_argument("--wav", action="store_true", help="the model's output as a sound file: previews/<tune>.wav")
    ap.add_argument("--no-install", action="store_true", help="leave the disc in build/lpt3: do not copy it to the root")
    ap.add_argument("--pmap", help="read the pitch map from this file and write this pass's measurements back to it")
    ap.add_argument("--variants", action="store_true", help="print every variant of each frame, one line each, and stop")
    ap.add_argument("--listing", type=int, metavar="LEVEL", choices=range(NL), help="print each frame (common block and this level's variant) with cycle counts, and stop")
    a = ap.parse_args()
    picker = not a.no_picker
    if picker and (a.check or a.flag):
        ap.error("--check and --flag go with --no-picker (the picker waits for a key: --check-picker runs it)")
    if a.check_picker and not picker:
        ap.error("--check-picker checks the disc with the picker")
    if a.listing is not None:
        return listing(Player(), a.listing)
    if a.variants:
        return variants(Player())
    pl, sym, cp = compile_song(a.rows or None, pmap=a.pmap or compiler.PMAPFILE)
    print("mixer's bank: code and tables %d bytes, samples %d, %d free; main RAM %d bytes free; in every bank %d bytes of code" % (
        sym["SMPB"] - 0x8000, len(cp.bmem), 0xC000 - sym["SMPB"] - len(cp.bmem), cp.free_main, sym["STRM0S"] - 0x8000))
    print("held frames enter at cycle %d with %d to spare; levels that play one up in the frame before an event: %s" % (
        pl.TH, pl.spare, {m: sorted(md.slip) for m, md in pl.frames.items()}))
    pm, line = cp.pitchmap()
    print(line)
    if a.pmap:
        json.dump(pm, open(a.pmap, "w"))
    secs = cp.nf * F / 2e6
    nbytes = sum(sum(len(p) for p in b) for b in cp.banks)
    if common.BLOCKS:
        print("%d frames (%.1f s), %d held (%.0f a second); %d records stored, %d bytes; %d pages used of %d in %d block banks, and the order's bank" % (
            cp.nf, secs, cp.nheld, cp.nheld / secs, len(cp.recs), nbytes, sum(len(b) for b in cp.banks[:-1]), (len(cp.banks) - 1) * cp.npages, len(cp.banks) - 1))
        print(cp.blockreport)
    else:
        print("%d frames (%.1f s), %d held (%.0f a second); %d records, %d bytes in %d stream banks (%d pages each)" % (
            cp.nf, secs, cp.nheld, cp.nheld / secs, len(cp.recs), nbytes, len(cp.banks), cp.npages))
    hf = np.array([f for f in cp.hfr if f >= cp.f0])
    stall = max(len(r) for r in np.split(hf, np.flatnonzero(np.diff(hf) != 1) + 1))
    print("longest run of held frames in the song: %d (%.1f ms); levels 0 and %d: %.2f%% and %.2f%% of frames" % (
        stall, stall * F / 2e3, NL - 1, 100 * (cp.lev[:cp.nf] == 0).mean(), 100 * (cp.lev[:cp.nf] == NL - 1).mean()))
    print("records:", cp.stats)
    path = os.path.join(OUT, "lpt3%s%s%s.ssd" % ("" if picker else "-nopicker", "-f1" if a.flag else "", "-r%d" % a.rows if a.rows else ""))
    dly = common.trim()
    for attempt in range(6):
        code, s2 = assemble(pl, dly)
        assert all(s2[k] == sym[k] for k in sym if not isinstance(sym[k], list)), "symbols moved"
        cp.sym = s2                             # (a change of trim may move the variants: the images take their addresses from here)
        nimg = common.disc(cp, code, s2, a.flag, picker, path)
        if not a.check:
            break
        dly = check(cp, path, nimg, a.flag, dly)
        if dly is True:
            break
    print("disc: %s (%d banks)" % (os.path.relpath(path, ROOT), nimg))
    if nimg > 7:
        sys.exit("the stream does not fit: %d banks, the machine has 7" % nimg)
    if a.check_picker:
        check_picker(cp, path, nimg)
    if picker and not a.rows and not a.pmap and not a.no_install:
        shutil.copyfile(path, os.path.join(ROOT, CFG["disc"]))
        print("wrote %s" % CFG["disc"])
    if a.wav:
        common.wav(cp, os.path.join(ROOT, "previews", "%s.wav" % common.TUNE), *(CFG["preview"] or (0.0, 1e9)))
        print("wrote previews/%s.wav" % common.TUNE)


if __name__ == "__main__":
    main()

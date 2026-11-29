#!/usr/bin/env python3
"""LPT2: lpt.py's 128-cycle single-trip tracker with the mixer in ONE bank.
(The second layer of lpt3.py, which is the program: this file is not run by
itself.)

A held frame fetches no samples, so the mixer's bank need not be mapped
while it runs: the event stream and its reader live in other banks.

  mixer bank M   the code, all the state, and channel 0's samples (the lead
                 and drum 2: voice 0 fetches from the bank, 4 cycles)
  stream banks   the first pages of the same code (the reader and the
                 records' handlers, at the same addresses), then the stream
  main RAM       the other samples (drums at the mix rate now there is room)

A held frame: page to the stream bank (svc), read a record there and move
on (the stream's position is that bank's own state), page back with the
count in X and one argument byte in Y, apply it, then the common block's
off-write and JMP (VTAB + sum) with the table's page switched to the HELD
variants (the level's on-write and nothing else; M: svc again, L: on).
Every record is op, count, at most one byte; nothing is restored at a
stream bank switch, because the mixer never moves.
"""
import argparse, json, os, re, subprocess, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
OUT = os.path.join(ROOT, "build", "lpt2")
os.environ.update(LP128_XCNT="1", LP128_X0="3", LP128_STCELL="1", LP128_M192="0", LP128_PBFREE="1", LP128_SPLITCNT="1", LP128_SPLITPA="1")
sys.path.insert(0, HERE)
import lp128gen as G
import lprt, lpt
from lprt import FS
from lpt import ON, OFF, NL, MAIN0, MAIN1, LOSPLIT, SIL, KV, NATIVE, DRUMS, Opt, BEEBASM, Seq

T, F = 4, 128
TRIPS = ("v", None)
FRAME = os.path.join(lpt.FRAMES, "frame-x23b.json")    # tables on voices 2 and 3: the store of voice 2's fraction is in the variants
TAB = (2, 3)
BV = 1                          # the voice that fetches from the mixer's bank (channel 0)
PV = 0                          # the plain voice: the first updated, so no carry into its fraction add: no drums there
BANKSMP = (1, 2)                # channel 0's samples: in the mixer's bank


class Player:
    nchain = 3

    def __init__(self):
        fr = json.load(open(FRAME))
        it = {i.name: i for i in G.items(4, TAB, fast=(BV,))}
        it.update({i.name: i for i in G.items(4, TAB, cells=True, fast=(BV,)) if i.name in ("p3l", "p3a", "p3b", "p3c")})
        cv = lambda o: [x if x == "W" else it[x] for x in o]
        self.tc, self.te = fr["tc"], fr["te"]
        self.corder = cv(fr["common"])
        self.vorders = {int(j): cv(o) for j, o in fr["var"].items()}
        names = fr["common"]
        assert names.index("sta") > names.index("v3") and names[-2:] == ["W", "ldon"] and names.count("W") == 1 and "p3l" not in names
        assert all(names.index("f%d" % c) < names.index("p0a") for c in range(4))       # every pointer moves after its fetch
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
        assert all(v in (0, 1) for v in self.cin.values()) and self.cin[BV] == 1 and all(self.cin[c] for c in TAB), self.cin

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
            if c == 3:
                q.op("LDA frc3", "FFFF"); q.op("ADC stc3", "FFFF")
            else:
                q.op(".fr%d LDA #0" % c, "FF"); q.op(".st%d ADC #127" % c, "FF")
        elif k == "pb":
            q.op("STA frc3" if c == 3 else "STA fr%d + 1" % c, "FFFF")
        elif k == "pc":
            q.op("BCC nc%d_%s" % (c, tag), "FF")
            q.L.append("    ASSERT HI(P%%) = HI(nc%d_%s)" % (c, tag))
            q.op("INC f%d + 1" % c, "FFFFFF")
            q.L.append(".bk%d_%s" % (c, tag))
            self.stubs.append(".nc%d_%s SEC : JMP bk%d_%s" % (c, tag, c, tag))
        elif k == "sum":
            if it.name == "sta":
                q.op("STA jv + 1", "FFFF")
            elif it.name[0] == "f":
                c = int(it.name[1])
                o = "LDY" if c in TAB else ("LDA" if c == 0 else "ADC")
                if c == BV:
                    q.op(".f%d %s SMPB" % (c, o), "FFFF")       # (the bank: fast)
                else:
                    q.op(".f%d %s &%04X" % (c, o, SIL), "FFFS")
            else:
                q.op(".v%s ADC VOL, Y" % it.name[1], "FFFF")
        elif k == "cnt":
            q.op("DEX", "FF"); q.op("BEQ S_%s" % tag, "FF")
            q.L.append("    ASSERT HI(P%%) = HI(S_%s)" % tag)
        elif k == "ldx":
            q.op("LDY #OFF", "FF")
        elif k == "ldon":
            q.op("LDY #ON", "FF")
        else:
            raise ValueError(k)
        assert q.t == G.cost(it.cyc, t0), (it.name, q.t, t0)

    def run(self, q, order, ws, tag, label=None):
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

    KINDS = (["PAGE%d" % c for c in range(4)] + ["NOPW", "NOPL"] + ["LO%d" % c for c in range(4)] + ["HI%d" % c for c in range(4)]
             + ["FR%d" % c for c in range(4)] + ["ST%d" % c for c in range(4)] + ["VLO%d" % c for c in TAB] + ["VHI%d" % c for c in TAB] + ["JV"]
             + ["NXA", "NXB", "NXC", "RSA", "RSB", "RSC", "BANK"])

    def handlers(self, t0, Wc, tct):
        tgt = {"LO%d" % c: "f%d + 1" % c for c in range(4)}
        tgt.update({"HI%d" % c: "f%d + 2" % c for c in range(4)})
        tgt.update({"FR%d" % c: "fr%d + 1" % c for c in range(3)})
        tgt.update({"ST%d" % c: "st%d + 1" % c for c in range(3)})
        tgt.update(FR3="frc3", ST3="stc3", JV="jv + 1", BANK="sbank")
        tgt.update({"VLO%d" % c: "v%d + 1" % c for c in TAB})
        tgt.update({"VHI%d" % c: "v%d + 2" % c for c in TAB})
        parts = {}
        for nm in self.KINDS:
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
            parts[nm] = (s, m)
        ts = max(s.t for s, _ in parts.values())
        while any(ts - s.t == 1 for s, _ in parts.values()):
            ts += 1
        blocks, self.mf, ends = [], [], set()
        for i, nm in enumerate(self.KINDS):
            s, m = parts[nm]
            s.padto(ts)
            s.op(".mf%d LDA #0" % i, "FF"); self.mf.append("mf%d" % i)
            s.op("STA ULA_PG", "FFFS")                      # back to the mixer's bank
            tm0 = s.t
            for a, c in m:
                s.op(a, c)
            s.padto(tm0 + 6)
            s.op("CPX #1", "FF")
            s.op("LDA #HI(VTABM)", "FF"); s.op("ADC #0", "FF"); s.op("STA jv + 2", "FFFF")
            s.op("LDY #OFF", "FF")
            slack = Wc - 3 - 3 - s.t
            if slack == 1 and tct == Wc - 4:
                slack = 0
            assert slack >= 0 and slack != 1, ("a held frame is %d cycles too long" % -slack, nm)
            s.pad(slack)
            ends.add(slack)
            blocks.append([".h_%s" % nm] + s.L + ["    JMP ctail"])
        self.spare = min(ends)
        return blocks

    def source(self, dly, sizes=None):
        tc, te = self.tc, self.te
        self.stubs, self.slip = [], set()
        # ---- the mixer's blocks: common first (its times set everything else)
        wsC = [w for w in G.writes(TRIPS, 0, tc, tc + F) if w in G.writes(TRIPS, NL - 1, tc, tc + F)][:1]
        q = Seq(tc)
        self.run(q, self.corder, wsC, "c", ".ctail")
        assert q.t == te - 5, (q.t, te)
        tct, Wc = q.tlabel, wsC[0][0]
        common = self.stubs + [".common"] + q.L + [".jv JMP (VTAB + 129)"]
        lev, ends, onend = {}, {}, {}
        for j in range(NL):
            self.stubs = []
            order = self.vorders[j]
            ws = G.writes(TRIPS, j, te - 3, tc + F - 3)
            q = Seq(te)
            self.run(q, order, ws, "v%d" % j)
            q.padto(tc + F - 3)
            V = [".V%d" % j] + q.L + ["    JMP common"] + self.stubs
            ci = [i for i, x in enumerate(order) if x != "W" and x.kind in ("cnt", "cntb")][0]
            qq = Seq(te)
            self.stubs = []
            self.run(qq, order[:ci + 1], ws[:sum(1 for x in order[:ci] if x == "W")], "x%d" % j)
            self.stubs = []
            q = Seq(qq.t + 1)                   # the stub: what follows the counter, a cycle later
            rest = order[ci + 1:]
            if self.run(q, rest, ws[len(ws) - sum(1 for x in rest if x == "W"):], "s%d" % j):
                self.slip.add(j)
            lev[j] = (V, q, list(self.stubs), ws)
            ends[j] = q.t
            onend[j] = ws[0][0] + 2
        TH = next(t for t in range(tc + F, tc + F + 16) if all(t - 3 - e >= 0 and t - 3 - e != 1 for e in ends.values())
                  and all(t + F - 3 - (o + F) >= 0 and t + F - 3 - (o + F) != 1 for o in onend.values()))
        self.TH = TH
        s = Seq(TH)
        s.op("LDA sbank", "FFFF"); s.op("STA ULA_PG", "FFFS")
        for c in ("FFFF", "FFFF", "FFFF", "FFFF", "FFFF", "FFFFF"):
            s.op("", c)
        hb = self.handlers(s.t, Wc + F, tct + F)
        mb = []
        for j in range(NL):
            V, q, st, ws = lev[j]
            q.padto(TH - 3)
            mb.append(V + [".S_v%d" % j] + q.L + ["    JMP svc"] + st)
            W = ws[0][0]
            q = Seq(te)
            q.write(W)
            q.padto(TH + F - 3 - F)
            mb.append([".HM%d" % j] + q.L + ["    JMP svc"])
            q = Seq(te)
            fix = [("LDA #HI(VTAB)", "FF"), ("STA jv + 2", "FFFF"), ("SEC", "FF")]     # (the table back, and the carry the frame starts with)
            first = W - 3 - te >= 8 and W - 3 - te - 8 != 1
            if first:
                for a, c in fix:
                    q.op(a, c)
            q.write(W)
            if not first:
                for a, c in fix:
                    q.op(a, c)
            q.padto(tc + F - 3)
            mb.append([".HL%d" % j] + q.L + ["    JMP common"])

        def pack(blocks, sz, tag):
            S = []
            if sz:
                pages = []
                for i in sorted(range(len(blocks)), key=lambda i: -sz[i]):
                    pg = next((p for p in pages if p[0] + sz[i] <= 256), None)
                    if pg is None:
                        pg = [0, []]
                        pages.append(pg)
                    pg[0] += sz[i]
                    pg[1].append(i)
                order = [(i, k == 0) for pg in pages for k, i in enumerate(pg[1])]
            else:
                order = [(i, True) for i in range(len(blocks))]
            for i, new in order:
                S += ["ALIGN &100" if new else "", ".%sS%d" % (tag, i)] + blocks[i] + [".%sE%d" % (tag, i)]
            return S

        nh = len(hb)
        S = ["\\ LPT2 player (generated by tools/lpt2.py)", "ULA_PG = &FE05 : ULA_CT = &FE06 : ULA_MC = &FE07", "ON = &32 : OFF = &36",
             "ORG &8000", "    JMP init", ".si EQUB 0",
             "\\ ---- in every bank: a held frame's way out to the stream and back",
             ".svc", "    LDA sbank", "    STA ULA_PG", "    LDX si", ".r0 LDA STRM0S, X", "    STA jh + 1",
             ".r2 LDY STRM0S + 2, X", ".r1 LDA STRM0S + 1, X", ".jh JMP (HTAB)",
             ".HTAB"] + ["    EQUW h_%s" % n for n in self.KINDS] + ["ASSERT HI(P% - 1) = HI(HTAB)"]
        S += pack(hb, sizes[:nh] if sizes else None, "A")
        S += ["ALIGN &100", ".STRM0S", "\\ ---- the mixer's bank only", ".sbank EQUB 0", ".frc3 EQUB 0", ".stc3 EQUB 128",
              ".init", "    SEI", "    LDA #ON : STA ULA_MC", "    LDY #0 : STY ULA_CT", "    LDY &7E : BEQ i0"]
        S += ["    NOP"] * 15 + ["    JMP i0", ".i0"] + ["    NOP"] * dly + ["    JMP svc", "ALIGN &100"] + common
        S += pack(mb, sizes[nh:] if sizes else None, "B")
        S += ["ALIGN &100", ".VTAB", "    SKIP 256", ".VTABM", "    SKIP 256", ".VTABL", "    SKIP 256", ".VOL", "    SKIP 512", ".SMPB"]
        S += ['PRINT "LPSYM", "VTAB", ~VTAB, "VOL", ~VOL, "STRM0S", ~STRM0S, "SMPB", ~SMPB, "HTAB", ~HTAB, "sbank", ~sbank']
        for nm in ("V", "HM", "HL"):
            S += ['PRINT "LP%s", ' % nm + ", ".join("~%s%d" % (nm, j) for j in range(NL))]
        for i in range(0, len(self.mf), 12):
            S += ['PRINT "LPMF", ' + ", ".join("~(%s + 1)" % m for m in self.mf[i:i + 12])]
        allb = [("A", i) for i in range(nh)] + [("B", i) for i in range(len(mb))]
        for i in range(0, len(allb), 12):
            S += ['PRINT "LPU", ' + ", ".join("~(%sE%d - %sS%d)" % (t, k, t, k) for t, k in allb[i:i + 12])]
        S += ['SAVE "build/lpt2/code.bin", &8000, SMPB']
        return "\n".join(S)


def assemble(pl, dly):
    sizes = None
    for _ in range(2):
        open(os.path.join(OUT, "player.asm"), "w").write(pl.source(dly, sizes))
        r = subprocess.run([BEEBASM, "-i", "build/lpt2/player.asm", "-v"], cwd=ROOT, capture_output=True, text=True)
        txt = r.stdout + r.stderr
        if r.returncode:
            sys.exit("\n".join(txt.splitlines()[-25:]))
        hx = lambda k: [int(x, 16) for l in txt.splitlines() if l.startswith(k) for x in re.findall(r"&([0-9A-F]+)", l[len(k):])]
        sizes = hx("LPU")
    line = [l for l in txt.splitlines() if l.startswith("LPSYM")][0]
    sym = {k: int(v, 16) for k, v in re.findall(r"([A-Za-z0-9]+)&([0-9A-F]+)", line[5:])}
    sym["V"], sym["HM"], sym["HL"], sym["MF"] = hx("LPV"), hx("LPHM"), hx("LPHL"), hx("LPMF")
    sym["STRM0"] = sym["STRM0S"]
    return open(os.path.join(OUT, "code.bin"), "rb").read(), sym


# ------------------------------------------------------------------ the compiler
RLEN = {"PAGE": 2, "NOPW": 2, "NOPL": 1, "NX": 1, "RS": 1}


class Compiler(lpt.Compiler):
    PRE = (0, 0, 0, 0)

    def rlen(self, kind):
        return next((v for k, v in RLEN.items() if kind.startswith(k)), 3)

    def makecfg(self):
        Opt.drum = 1.0                      # drums at the mix rate: a step of exactly one sample a frame
        return lpt.cfg()

    def makemem(self, sg):
        lm = np.frombuffer(sg["mem"], np.uint8)
        SMPB = self.sym["SMPB"]

        def lay(base0, room, which):
            mem, info = bytearray([32] * 256), {}
            for s in sorted(which, key=lambda s: (sg["smp"][s]["loop"] is None, s)):
                sm = sg["smp"][s]
                a = sm["addr"] - lprt.Cfg.main0
                nat = NATIVE.get(s, 64)
                n = sm["n"]
                if sm["loop"]:
                    ls, ll = sm["loop"]
                    n = ls + ll
                    while (base0 + len(mem) + ls) & 255:
                        mem.append(32)
                info[s] = dict(base=base0 + len(mem), n=n, loop=sm["loop"], nat=nat)
                mem += lpt.scale(lm[a:a + n], nat, nat).tobytes()
            assert len(mem) <= room, "samples: %d bytes, room for %d" % (len(mem), room)
            return mem, info
        self.bmem, self.binfo = lay(SMPB, 0xC000 - SMPB, BANKSMP)
        mem, info = lay(MAIN0, MAIN1 - MAIN0, [s for s in sg["smp"] if s != 1])
        self.used2 = len(self.bmem)
        return bytes(mem) + bytes([32] * (MAIN1 - MAIN0 - len(mem))), info, len(mem)

    def init2(self):
        self.vts = {c: (64, 64) for c in TAB}
        if NL - 1 in self.pl.slip:
            # a service entered at the deepest level would cut a level deeper still, past the end of the tick
            # (a cut that swallows the tick clock's high time loses a tick): the deepest level is left unused
            self.LT = lpt.leveltab(self.C, NL - 1)
        self.SILB = self.sym["SMPB"]
        self.M[self.SILB:self.SILB + len(self.bmem)] = np.frombuffer(bytes(self.bmem), np.uint8)
        self.V[BV]["hi"] = self.SILB >> 8
        self.limit = 250

    def sinfo(self, nt):
        return self.binfo[nt["s"]] if nt["c"] == 0 else self.info[nt["s"]]

    def silpage(self, v):
        return self.SILB >> 8 if v == BV else SIL >> 8

    def stv(self, v, st):
        # the operand is the step less the carry the add meets: with a carry in, 255 + 1 is a step of exactly one
        assert 0 < st <= 255 + self.pl.cin[v], (v, st)
        return st - self.pl.cin[v]

    def turn(self, final=False):
        if final or len(self.banks[-1]) == self.npages:
            for n in ("RSA", "RSB", "RSC"):
                self.put([n])
            rec = ["BANK", 0, 0]                    # (its argument, the next stream bank, is the loader's to fill)
            self.recs.append((len(self.banks) - 1, 0, 253, rec))
            self.stats["BANK"] = self.stats.get("BANK", 0) + 1
            self.held()
            if not final:
                self.banks.append([bytearray()])
        else:
            for n in ("NXA", "NXB", "NXC"):
                self.put([n])
            self.banks[-1].append(bytearray())

    def ptr(self, v, lo, hi):
        V = self.V[v]
        self.emit("LO%d" % v, lo)
        V["lo"] = lo
        self.emit("HI%d" % v, hi)
        V["hi"] = hi

    def restore(self):
        for c in range(4):
            v = self.V[c]
            self.ptr(c, v["lo"], v["hi"])
            self.emit("ST%d" % c, self.stv(c, v["st"]))
            self.emit("FR%d" % c, v["fr"])
        for c in TAB:
            self.settab(c, self.vts[c], force=True)
        self.emit("JV", self.jv)

    def settab(self, v, k, force=False):
        if k != self.vts[v] or force:
            a = self.taddr(k)
            self.emit("VLO%d" % v, a & 255)
            self.emit("VHI%d" % v, a >> 8)
            self.vts[v] = k

    def start(self, v, nt, lo, hi):
        V = self.V[v]
        st = min(nt["step"], 255 + self.pl.cin[v])      # (the plain voice has no carry in: a drum there would step 255/256)
        if st != nt["step"]:
            self.stats["flat"] = self.stats.get("flat", 0) + 1
        self.ptr(v, lo, hi)
        V.update(ch=nt["c"], pend=False, pre=False)
        nt["voice"] = v
        if st != V["st"]:
            self.emit("ST%d" % v, self.stv(v, st))
            V["st"] = st
        if v in TAB:
            self.voltab(nt)

    def voltab(self, nt):
        self.settab(nt["voice"], self.table(self.sg["vols"][nt["vix"]] if nt["needs"] else nt["nat"], nt["nat"]))

    def freev(self, prefer=None, tab=False):
        fr = [v for v in (TAB if tab else (PV,)) if self.V[v]["ch"] is None]
        return prefer if prefer in fr else (fr[0] if fr else None)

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
                elif nt["voice"] in TAB:
                    self.voltab(nt)
                elif nt["voice"] is None and v >= nt["thr"] and c:
                    w = self.freev()
                    if w is not None:
                        a = self.sinfo(nt)["base"] + (nt["off"] >> 8)
                        self.start(w, nt, a & 255, a >> 8)
                        self.stats["late"] = self.stats.get("late", 0) + 1
            elif n < 0:
                self.drop(c)
            else:
                prev[c] = nt["voice"] if nt else None
                self.drop(c, quiet=True)
                notes.append((c, n, v))
        for c, n, v in notes:
            s, p, _ = self.sg["notes"][n]
            nat = NATIVE.get(s, 64)
            life = self.life[(r, c)]
            nt = dict(c=c, s=s, n=n, nat=nat, vix=self.vix[v], step=lprt.step16(self.sg, self.C, s, p), voice=None, off=0,
                      needs=any(x != nat for x in life if x > 0), thr=Opt.mute_drum if s in DRUMS else Opt.mute_tonal)
            self.ch[c] = nt
            base = self.sinfo(nt)["base"]
            w = None
            if c == 0:
                assert s in BANKSMP
                w = BV                                  # channel 0 is the bank voice: its samples are there
                if nt["needs"]:
                    self.stats["ch0vol"] = self.stats.get("ch0vol", 0) + 1
            elif nt["needs"]:
                w = self.freev(prev.get(c), tab=True)
                if w is None:
                    o = [t for t in TAB if not self.note_of(t)["needs"]]
                    o.sort(key=lambda t: self.note_of(t)["s"] in DRUMS)       # (a tonal note for the plain voice if there is one)
                    if o and self.freev() is not None:
                        ot, V = self.note_of(o[0]), self.V[o[0]]
                        V["ch"] = None
                        self.start(self.freev(), ot, V["lo"], V["hi"])
                        self.stats["moved"] = self.stats.get("moved", 0) + 1
                        w = o[0]
                    elif v >= nt["thr"] and self.freev() is not None:
                        w = self.freev()
                        self.stats["loud"] = self.stats.get("loud", 0) + 1
                        self.conf = getattr(self, "conf", []) + [("loud", r, c, s, v, [self.note_of(t)["s"] for t in TAB])]
                    else:
                        self.stats["muted"] = self.stats.get("muted", 0) + 1
                        self.conf = getattr(self, "conf", []) + [("muted", r, c, s, v, [self.note_of(t)["s"] for t in TAB])]
            elif s in DRUMS:                            # a drum at its stored volume: a table voice (its table the plain one) if one is free
                w = self.freev(prev.get(c), tab=True)
                if w is None and self.freev() is not None:
                    o = [t for t in TAB if not self.note_of(t)["needs"] and self.note_of(t)["s"] not in DRUMS]
                    if o:                               # a tonal note that needs no table moves to the plain voice
                        ot, V = self.note_of(o[0]), self.V[o[0]]
                        V["ch"] = None
                        self.start(self.freev(), ot, V["lo"], V["hi"])
                        self.stats["moved"] = self.stats.get("moved", 0) + 1
                        w = o[0]
                    else:
                        w = self.freev()
            else:
                w = self.freev(prev.get(c))
                if w is None:
                    w = self.freev(prev.get(c), tab=True)
            if w is not None:
                self.start(w, nt, base & 255, base >> 8)
        for v in range(4):
            if self.V[v]["ch"] is None:
                self.silence(v)

    def mix(self, f, N, b):
        S = b[0] + b[1] + 1
        for c in TAB:
            S = S + self.tabdata[self.tabs[self.vts[c]]][b[c]]
        assert S.max() <= 253
        self.lev[f:f + N] = self.LT[(S - 1) // 2]
        self.jv = int(S[-1])
        self.f += N
        self.hold = int(self.lev[self.f - 1])
        if self.hold in self.pl.slip:
            self.lev[self.f - 1] += 1

    def images(self, code):
        sym, pl = self.sym, self.pl
        m = bytearray(code)
        for nm, off in (("V", 0), ("HM", 256), ("HL", 512)):
            o = sym["VTAB"] - 0x8000 + off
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
        imgs = [bytearray(code[:s0]) + bytearray(0x4000 - s0) for _ in self.banks]
        for b, pg, pos, rec in self.recs:
            by = bytes([op[rec[0]]] + [int(x) & 255 for x in rec[1:]])
            assert len(by) == self.rlen(rec[0]), rec
            a = s0 + 256 * pg + pos
            imgs[b][a:a + len(by)] = by
        return [m] + imgs


def disc(cp, code, sym, flag, name):
    import ssd
    imgs = cp.images(code)
    NPARK = (LOSPLIT - lpt.PARK0) // 256
    PARK = 0xC000 - 256 * NPARK
    if sym["STRM0S"] + 256 * len(cp.banks[-1]) > PARK:
        imgs.append(bytearray(0x4000))
    sb, g = lpt.startblock(flag), getattr(cp, "gap", b"")       # (g: samples in what the start block leaves of its pages)
    assert lpt.SBLEN + len(g) <= 512
    low = sb[:512 - len(g)] + g + cp.memb[:LOSPLIT - MAIN0]
    imgs[-1][PARK - 0x8000:] = low
    open(os.path.join(lpt.OUT, "lpt2load_cfg.asm"), "w").write(
        "NBANKS = %d\nPARK = &%04X\nNPARK = %d\nPARKTO = &%04X\nSBANK = &%04X\nBARG = &%04X\nNFIX = %d\n" % (
            len(imgs), PARK, NPARK, lpt.PARK0, sym["sbank"], sym["STRM0S"] + 255, len(sym["MF"])))
    fx = [a - 0x8000 + 0x2000 for a in sym["MF"]]
    open(os.path.join(lpt.OUT, "lpt2load_tab.asm"), "w").write(
        ".fixlo EQUB " + ", ".join("&%02X" % (a & 255) for a in fx) + "\n.fixhi EQUB " + ", ".join("&%02X" % (a >> 8) for a in fx) + "\n")
    r = subprocess.run([BEEBASM, "-i", "src/loader.asm"], cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        sys.exit(r.stdout + r.stderr)
    files = [("!BOOT", 0, 0, b"*RUN LTLOAD\r"), ("LTLOAD", 0x0900, 0x0900, open(os.path.join(lpt.OUT, "lpt2load.bin"), "rb").read())]
    files += [("LTB%d" % i, 0x2000, 0x2000, bytes(im)) for i, im in enumerate(imgs)]
    files.append(("LTM", LOSPLIT, LOSPLIT, cp.memb[LOSPLIT - MAIN0:]))
    path = os.path.join(lpt.OUT, name)
    ssd.make(path, "LPT2", 3, files)
    return path, len(imgs)

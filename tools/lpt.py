#!/usr/bin/env python3
"""LPT: the first layer of the 128-cycle tracker (lpt3.py is the program;
lpt2.py and this file are what it is built on, and are not run by themselves).

This was the first version: the whole Lost Patrol MOD mixed on the Electron
every 128 cycles (15.6 kHz) and played on the notched carrier, one trip a
frame, with the code in every bank.  What follows describes that design.
lpt2.py and lpt3.py replace its player and its record set; they keep its
sample preparation, its compiler's structure (the exact model of the player),
the start block, the emulator run and the scoring.

The frame is lp128gen's proven one with one change (the frame counter
in X: DEX : BEQ; Y indexes the volume table and is loaded with each trip
value): a COMMON block (one copy: all state is in its operands) and 15 level
VARIANTS.  Voices 0-2 fetch a pre-scaled byte; voice 3 goes through a volume
table.  All samples are in main RAM (&0400-&7FFF); a voice's pointer is a
page and a low byte that wraps, so every page step is an EVENT.

Events are a stream of records in the banks, compiled here from an exact
model of the player.  When X runs out the variant branches to its stub, which
finishes the frame and enters that level's HELD frame: the same trip, no
pointer moves, one record obeyed (work, constant time).  A record's count
byte is the frames until the next service (0: another record next frame).

  [op][cnt]                 PAGEc (INC a pointer's page), NOPW
  [op][cnt][v]              POKE of one state byte (page, fraction, jv), ST3_k
  [op][cnt][lo][hi][step]   NOTEc (voices 0-2)
  [op][cnt][lo][hi]         PTR3, VOL (voice 3's pointer, its table)
  [op]                      NXk (stream page), RSk (readers back to the start)
  [op][0][bank]             BANK

Each bank holds the same code; a bank's stream begins by setting every state
byte (the compiler knows them all), so nothing is copied at a bank switch.
"""
import argparse, json, os, re, subprocess, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
OUT = os.path.join(ROOT, "build", "lpt")
os.environ.setdefault("LP128_XCNT", "1")
os.environ.setdefault("LP128_X0", "3")
sys.path.insert(0, HERE)
import lp128gen as G
import lprt
from lprt import FS

BEEBASM = os.environ.get("BEEBASM", os.path.expanduser("~/elite-electron-tools/beebasm"))
CLKH = os.environ.get("CLKH", os.path.join(ROOT, "clkh", "build", "clkh"))
ROMS = os.environ.get("ELK_ROMS", os.path.expanduser("~/elite-electron-roms"))
FRAMES = os.path.join(ROOT, "data", "frames")       # lp128gen's search results (tools/lpframes.py writes them)
VSYNC = os.path.join(ROOT, "src", "vsync.asm")


def trim(name):
    """The start-up trim (NOPs before the first frame): build/<name>/trim.json if a --check has written one, or
    else the value shipped in data/trim, or else 0 (and --check finds it)."""
    for f in (os.path.join(ROOT, "build", name, "trim.json"), os.path.join(ROOT, "data", "trim", name + ".json")):
        if os.path.exists(f):
            return json.load(open(f))["dly"]
    return 0
ON, OFF, NL, T = 0x32, 0x36, 15, 4
MAIN0, MAIN1, LOSPLIT = 0x0400, 0x8000, 0x1E00
SIL = MAIN0                     # the silent page
KV = 0.5                        # 5-bit voices: twice the sum of four is the JMP (table)'s index
NATIVE = {3: 59}                # the volume a sample is stored at (else 64)
DRUMS = (2, 4, 5)
RF = 2500                       # frames a row


class Opt:
    drum = 0.7                  # drums' stored samples a frame
    mute_tonal = 40             # a note that cannot have the table: played as stored if its loudest volume is at least this, else not at all
    mute_drum = 20
    pre = float(os.environ.get("LPT_PRE", 3.0))         # the stored samples' gain (each voice clips at 1 / pre of full scale; the level table
                                                        # allows for it).  lpt3.py --plain uses 2.


def pairs(name, default, conv):
    """{sample: value} from the environment ("3:6508,6:1.03"), or the default."""
    e = os.environ.get(name)
    return {int(k): conv(v) for k, v in (x.split(":") for x in e.split(","))} if e else dict(default)


LOOP = pairs("LPT_LOOP", {3: 6508}, int)                    # stored loop lengths (even), for samples the player wraps itself
RHO = pairs("LPT_RHO", {1: 0.9815, 6: 1.0315}, float)       # stored rates of the tonal samples, chosen so that their notes fall near whole steps


# ------------------------------------------------------------------ the song and the samples
def cfg():
    class C(lprt.Cfg):
        pass
    C.T, C.drum, C.aa, C.leak, C.gain, C.KV = T, Opt.drum, 0.0, False, lprt.Cfg.gain / KV, KV
    if LOOP:
        C.looplen = dict(LOOP)
    if RHO:
        C.rho = dict(lprt.Cfg.rho)
        C.rho.update(RHO)
    return C


def scale(q7, v, nat):
    """7-bit stored sample -> the byte a voice adds (twice a 5-bit value about 16)."""
    return (2 * np.clip(np.round(16 + Opt.pre * (np.asarray(q7, float) - 64.0) * (15.75 / 63.5) * nat / 64.0 * v / nat), 0, 31)).astype(np.uint8)


def voltable(v, nat):
    """Voice 3's table for volume v of a sample stored at nat: indexed by the stored byte (even, 0..62)."""
    q = np.arange(32)
    t = np.zeros(64, np.uint8)
    t[0::2] = 2 * np.clip(np.round(16 + (q - 16.0) * v / nat), 0, 31)
    return t


def memory(sg):
    """Main RAM from MAIN0: the silent page, then the samples.  Returns (bytes, {sample: info})."""
    mem = bytearray([32] * 256)
    lm = np.frombuffer(sg["mem"], np.uint8)
    info = {}
    order = sorted(sg["smp"], key=lambda s: (sg["smp"][s]["loop"] is None, s))
    for s in order:
        sm = sg["smp"][s]
        a = sm["addr"] - lprt.Cfg.main0
        nat = NATIVE.get(s, 64)
        if sm["loop"]:
            ls, ll = sm["loop"]
            n = ls + ll
            while (MAIN0 + len(mem) + ls) & 255:
                mem.append(32)
        else:
            n = sm["n"]
        base = MAIN0 + len(mem)
        mem += scale(lm[a:a + n], nat, nat).tobytes()
        info[s] = dict(base=base, n=n, loop=sm["loop"], nat=nat)
    assert MAIN0 + len(mem) <= MAIN1, "samples: %d bytes, room for %d" % (len(mem), MAIN1 - MAIN0)
    return bytes(mem) + bytes([32] * (MAIN1 - MAIN0 - len(mem))), info, len(mem)


def leveltab(C, nl=NL):
    """Sum of the four 5-bit values (0..124) -> level (0 .. nl - 1)."""
    k = np.arange(128)
    xf = lprt.clipcurve((k - 64.0) / Opt.pre, C)
    return np.clip(np.round((nl - 1) / 2 - (xf - 0.5) / 0.47 * (nl - 1) / 2), 0, nl - 1).astype(int)


# ------------------------------------------------------------------ the player's source
class Seq:
    def __init__(self, t):
        self.t, self.L = t, []

    def op(self, asm, cyc):
        self.L.append("    " + asm)
        self.t = G.cost(cyc, self.t)

    def pad(self, n):
        assert n >= 0 and n != 1, n
        o = []
        if n & 1:
            o.append("JMP P% + 3")
            n -= 3
        o += ["NOP"] * (n // 2)
        for i in range(0, len(o), 8):
            self.L.append("    " + " : ".join(o[i:i + 8]))
        self.t += 2 * (n // 2) + (3 if o and o[0].startswith("JMP") else 0)

    def padto(self, t):
        self.pad(t - self.t)

    def write(self, W):
        """STY ULA_MC with its slow cycle at W; returns the cycles it is late (0, or 2 if it could not be reached)."""
        gap = W - 3 - self.t
        late = 0
        if gap < 0:
            assert gap == -1, gap
            late, W, gap = 2, W + 2, 1
        self.pad(gap - (gap & 1))
        self.op("STY ULA_MC", "FFFS")
        assert self.t == W + 2, (self.t, W)
        return late


class Player:
    """Generates the bank's code.  Times are clkh stamps mod 128 as lp128gen has them."""

    HKINDS = (["PAGE%d" % c for c in range(4)] + ["NOPW", "NOPL"] + ["HI%d" % c for c in range(4)] + ["FR%d" % c for c in range(4)]
              + ["JV"] + ["ST%d" % c for c in range(3)] + ["PTR%d" % c for c in range(4)] + ["VOL"])

    def __init__(self):
        r = G.cv(cells=(3,), trips=("v", None), jp=5, tables=(3,))
        assert r
        self.tc, self.corder, self.te, self.vorders = r
        assert [i if i == "W" else i.name for i in self.corder] == "p0a p0c p0b p1a p1c p1b p2a p2c p2b f0 f1 f2 f3 v3 ldx W ldon".split()
        self.F = 128
        self.slip = set()
        self.st3 = []

    def item(self, q, it, tag):
        k, c = it.kind, getattr(it, "c", None)
        if k == "pa":
            if it.common:
                q.op(".fr%d LDA #0" % c, "FF")
                q.op(".st%d ADC #127" % c, "FF")
            else:
                q.op("LDA frc3", "FFFF")
                q.op(".st3_%s ADC #128" % tag, "FF")
                self.st3.append("st3_%s" % tag)
        elif k == "pb":
            q.op("STA fr%d + 1" % c if it.common else "STA frc3", "FFFF")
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
                q.op(".f%d %s &%04X" % (c, "LDY" if c == 3 else ("LDA" if c == 0 else "ADC"), SIL), "FFFS")
            else:
                q.op(".v3 ADC VOL, Y", "FFFF")
        elif k == "cnt":
            q.op("DEX", "FF")
            q.op("BEQ S_%s" % tag, "FF")
            q.L.append("    ASSERT HI(P%%) = HI(S_%s)" % tag)
        elif k == "ldx":
            q.op("LDY #OFF", "FF")
        elif k == "ldon":
            q.op("LDY #ON", "FF")
        else:
            raise ValueError(k)

    def run(self, q, order, ws, tag):
        wi = 0
        late = 0
        for it in order:
            if it == "W":
                late += q.write(ws[wi][0] + late)
                wi += 1
            else:
                self.item(q, it, tag)
        assert wi == len(ws)
        return late

    def handlers(self, t0):
        """The records' code, each run from t0 (after the prelude) and padded to one length.  Returns (lines, end time)."""
        tgt = {"HI%d" % c: "f%d + 2" % c for c in range(4)}
        tgt.update({"FR%d" % c: "fr%d + 1" % c for c in range(3)})
        tgt.update(FR3="frc3", JV="jv + 1")
        tgt.update({"ST%d" % c: "st%d + 1" % c for c in range(3)})
        H = []

        def adv(q, n):
            if n <= 3:
                for _ in range(n):
                    q.op("INX", "FF")
                q.op("STX si", "FFFF")
            else:
                q.op("TXA", "FF"); q.op("CLC", "FF"); q.op("ADC #%d" % n, "FF"); q.op("STA si", "FFFF")

        def tail(q):
            q.op("CPY #1", "FF"); q.op("TYA", "FF"); q.op("TAX", "FF")

        names = list(self.HKINDS)
        nst = (len(self.st3) + 3) // 4
        names += ["ST3_%d" % i for i in range(nst)]
        for nm in names:
            q = Seq(t0)
            if nm.startswith("PAGE"):
                q.op("INC f%s + 2" % nm[4], "FFFFFF"); adv(q, 2); tail(q)
            elif nm == "NOPW":
                adv(q, 2); tail(q)
            elif nm == "NOPL":                  # a byte: 255 frames
                adv(q, 1); q.op("LDY #255", "FF"); tail(q)
            elif nm in tgt:
                q.op("STA %s" % tgt[nm], "FFFF"); adv(q, 3); tail(q)
            elif nm.startswith("PTR") or nm == "VOL":
                a = "v3" if nm == "VOL" else "f" + nm[3]
                q.op("STA %s + 1" % a, "FFFF")
                q.op(".rd%d LDA STRM0 + 3, X" % len(self.rd), "FFFF"); self.rd.append(3)
                q.op("STA %s + 2" % a, "FFFF")
                adv(q, 4); tail(q)
            else:
                i = int(nm[4:])
                for l in self.st3[4 * i:4 * i + 4]:
                    q.op("STA %s + 1" % l, "FFFF")
                adv(q, 3); tail(q)
            H.append((nm, q))
        # the chains: stream page on (NX), readers back to the start (RS), then BANK
        nrd = len(self.rd)
        grp = [list(range(i, min(i + 3, nrd))) for i in range(0, nrd, 3)]
        for gi, g in enumerate(grp):
            q = Seq(t0)
            for i in g:
                q.op("INC rd%d + 2" % i, "FFFFFF")
            q.op("INX", "FF"); q.op("STX si", "FFFF"); q.op("CLC", "FF")
            H.append(("NX%d" % gi, q))
            q = Seq(t0)
            q.op("LDA #HI(STRM0)", "FF")
            for i in g:
                q.op("STA rd%d + 2" % i, "FFFF")
            q.op("INX", "FF"); q.op("STX si", "FFFF"); q.op("CLC", "FF")
            H.append(("RS%d" % gi, q))
        q = Seq(t0)
        for i in range(3):
            q.op("INC r%d + 2" % i, "FFFFFF")
        q.op("LDA #0", "FF"); q.op("STA si", "FFFF"); q.op("CLC", "FF")
        H.append(("NXL", q))
        q = Seq(t0)
        q.op("LDA #HI(STRM0)", "FF")
        for i in (0, 1, 2):
            q.op("STA r%d + 2" % i, "FFFF")
        q.op("LDA #253", "FF"); q.op("STA si", "FFFF"); q.op("CLC", "FF")     # (the BANK record: the end of the stream's first page)
        H.append(("RS%d" % len(grp), q))
        for k in range(8):
            q = Seq(t0)
            q.op("LDA #0", "FF"); q.op("STA si", "FFFF")
            q.op("LDX jr + 1", "FFFF")          # (the way back to this level's code is state too: carried over in X)
            q.op("LDA BTAB + %d" % k, "FFFF"); q.op("STA ULA_PG", "FFFS"); q.op("STX jr + 1", "FFFF"); q.op("CLC", "FF")
            H.append(("BANK%d" % k, q))
        self.nchain = len(grp) + 1
        end = max(q.t for _, q in H)
        while any(end - q.t == 1 for _, q in H):
            end += 1
        L = []
        for nm, q in H:
            q.padto(end)
            q.op("JMP hret", "FFF")
            L += ["IF (P% AND 255) > 190 : ALIGN &100 : ENDIF", ".h_%s" % nm] + q.L
        self.hnames = [nm for nm, _ in H]
        return L, end + 3 + 5

    def source(self, dly, sizes=None, flagnops=15):
        tc, te, F = self.tc, self.te, self.F
        self.stubs, self.st3, self.rd, self.slip = [], [], [], set()
        S = ["\\ LPT player (generated by tools/lpt.py)", "ULA_PG = &FE05 : ULA_CT = &FE06 : ULA_MC = &FE07", "ON = &32 : OFF = &36",
             "ORG &8000", ".init", "    SEI", "    LDA #ON : STA ULA_MC", "    LDY #0 : STY ULA_CT", "    LDY &7E : BEQ i0"]
        S += ["    NOP"] * flagnops + ["    JMP i0", ".i0"] + ["    NOP"] * dly + ["    LDY #ON", "    JMP H_7"]
        S += [".si EQUB 0", ".frc3 EQUB 0", ".BTAB SKIP 8", "ALIGN &100"]
        # ---- common
        wsC = [w for w in G.writes(("v", None), 0, tc, tc + F) if w in G.writes(("v", None), NL - 1, tc, tc + F)][:1]
        q = Seq(tc)
        self.run(q, self.corder, wsC, "c")
        assert q.t == te - 5, (q.t, te)
        S += self.stubs + [".common"] + q.L + [".jv JMP (VTAB + 129)"]
        # ---- the levels
        ends = {}
        body = {}
        for j in range(NL):
            self.stubs = []
            order = self.vorders[j]
            ws = G.writes(("v", None), j, te - 3, tc + F - 3)
            q = Seq(te)
            self.run(q, order, ws, "v%d" % j)
            q.padto(tc + F - 3)
            V = [".V%d" % j] + q.L + ["    JMP common"] + self.stubs
            # the stub: what follows the counter, a cycle later
            ci = [i for i, it in enumerate(order) if it != "W" and it.kind == "cnt"][0]
            qq = Seq(te)
            n0 = len(self.st3)
            self.stubs = []
            self.run(qq, order[:ci + 1], [w for w in ws][:sum(1 for it in order[:ci] if it == "W")], "x%d" % j)
            del self.st3[n0:]
            self.stubs = []
            q = Seq(qq.t + 1)
            rest = order[ci + 1:]
            late = self.run(q, rest, ws[len(ws) - sum(1 for it in rest if it == "W"):], "s%d" % j)
            if late:
                self.slip.add(j)
            body[j] = (V, q, list(self.stubs))
            ends[j] = q.t
        TH = next(t for t in range(tc + F, tc + F + 12, 2) if all(t - e >= 0 and t - e != 1 for e in ends.values()))
        hl, tw = self.handlers(TH + 6 + 3 + 25)
        Woff, Won = 21 + 2 * F, 33 + 2 * F
        for j in range(NL):
            V, q, st = body[j]
            q.padto(TH)
            H = [".H_%d" % j]
            h = Seq(TH)
            h.op("LDA #LO(RTAB) + %d" % (2 * j), "FF"); h.op("STA jr + 1", "FFFF"); h.op("JMP work", "FFF")
            h.t = tw
            h.L.append(".R_%d" % j)
            h.op("BCC M_%d" % j, "FF")
            h.L.append(".hb_%d" % j)
            for path in ("last", "more"):
                p = Seq(h.t + (1 if path == "more" else 0))
                p.op("LDY #OFF", "FF")
                assert p.write(Woff) == 0
                p.op("LDY #ON", "FF")
                assert p.write(Won + 2 * j) == 0
                if path == "last":
                    p.padto(tc + 2 * F - 3)
                    h.L += p.L + ["    JMP common", ".M_%d" % j]
                else:
                    p.padto(TH + F - 3)
                    h.L += p.L + ["    JMP H_%d" % j, "    ASSERT HI(M_%d) = HI(hb_%d)" % (j, j)]
            S += ["IF (P%% AND 255) > 256 - %d : ALIGN &100 : ENDIF" % (sizes[j] if sizes else 200)] + V + [".S_v%d" % j] + q.L + H + h.L + st + [".UE%d" % j]
        self.TH, self.ends = TH, ends
        # ---- work
        S += ["IF (P% AND 255) > 200 : ALIGN &100 : ENDIF", ".work", "    LDX si",
              ".r0 LDA STRM0, X", "    STA jh + 1", ".r1 LDY STRM0 + 1, X", ".r2 LDA STRM0 + 2, X", ".jh JMP (HTAB)"] + hl + [".hret", ".jr JMP (RTAB)"]
        S += ["ALIGN &100", ".HTAB"] + ["    EQUW h_%s" % n for n in self.hnames]
        S += ["ASSERT P% - HTAB <= 128", "ALIGN &80", ".RTAB"] + ["    EQUW R_%d" % j for j in range(NL)]
        S += ["ALIGN &100", ".VTAB", "    SKIP 256", ".VOL", "    SKIP 512", ".STRM0"]
        S += ['PRINT "LPSYM", "VTAB", ~VTAB, "VOL", ~VOL, "STRM0", ~STRM0, "BTAB", ~BTAB, "frc3", ~frc3']
        S += ['PRINT "LPV", ' + ", ".join("~V%d" % j for j in range(NL))]
        S += ['PRINT "LPU", ' + ", ".join("~(UE%d - V%d)" % (j, j) for j in range(NL))]
        S += ['SAVE "build/lpt/code.bin", init, STRM0']
        return "\n".join(S)


def assemble(pl, dly):
    sizes = None
    for _ in range(2):          # (the second time each level's code is packed by its measured size)
        open(os.path.join(OUT, "player.asm"), "w").write(pl.source(dly, sizes))
        r = subprocess.run([BEEBASM, "-i", "build/lpt/player.asm", "-v"], cwd=ROOT, capture_output=True, text=True)
        txt = r.stdout + r.stderr
        if r.returncode:
            sys.exit("\n".join(txt.splitlines()[-25:]))
        line = lambda k: [l for l in txt.splitlines() if l.startswith(k)][0][len(k):]
        sizes = [int(x, 16) for x in re.findall(r"&([0-9A-F]+)", line("LPU"))]
    sym = {k: int(v, 16) for k, v in re.findall(r"([A-Za-z0-9]+)&([0-9A-F]+)", line("LPSYM"))}
    sym["V"] = [int(x, 16) for x in re.findall(r"&([0-9A-F]+)", line("LPV"))]
    return open(os.path.join(OUT, "code.bin"), "rb").read(), sym


PARK0 = 0x0200                  # the start block (two pages), then main RAM from MAIN0, are parked in the last bank


SILFILL = False                 # the stack page as the main-RAM voices' silent page (nothing uses the stack once the player runs)


def startblock(flag, org=None):
    """Main RAM &0200-&03FF: the last thing run before the player (the display sync, src/vsync.asm),
    entered at &0200 with the first bank's number in &7F."""
    os.makedirs(OUT, exist_ok=True)
    v = open(VSYNC).read()
    v = v[v.index("MACRO VLONGDLY"):] + "\n"
    org = PARK0 if org is None else org
    for pad in range(0, 200, 4):
        src = ("ULA_ST = &FE00 : ULA_PG = &FE05 : ROMSEL = &F4 : vclr = &7D : VLONG = 39944\nORG &%04X\n.go2\n" % org
               + "    LDA #%d : STA &7E\n    JSR vsync\n%s    LDA #12 : STA ULA_PG : LDA &7F : STA ULA_PG\n    JMP &8000\n" % (
                   flag, "    LDX #0 : LDA #32\n.silf\n    STA &0100, X : INX : BNE silf\n" if SILFILL else "")
               + re.sub(r"SKIP \d+\n\.vsync", "SKIP %d\n.vsync" % pad, v) + ".vend\nASSERT vend <= go2 + 512\nSAVE \"build/lpt/start.bin\", go2, vend\n")
        open(os.path.join(OUT, "start.asm"), "w").write(src)
        r = subprocess.run([BEEBASM, "-i", "build/lpt/start.asm"], cwd=ROOT, capture_output=True, text=True)
        if not r.returncode:
            b = open(os.path.join(OUT, "start.bin"), "rb").read()
            global SBLEN
            SBLEN = len(b)                  # (what is left of its two pages is free)
            return b + bytes(512 - len(b))
    sys.exit(r.stdout + r.stderr)




def emulate(path, secs):
    log = os.path.join(OUT, "emu.log")
    subprocess.run([CLKH, "--rompath", ROMS, "--media", path, "--shiftbreak", "1000000", "--soundlog", log, "boot", str(secs)],
                   env=dict(os.environ, ELKSDLAYOUT="1", ELKSDDFS7="1", SWFILL="rand:7"), capture_output=True)
    ev = np.array([(int(l.split()[0]), int(l.split()[2], 16)) for l in open(log) if l.split()[1] == "7"], np.int64)
    return ev[:, 0], ev[:, 1]


def score(cp, start, secs):
    import lp128
    y = lp128.ticks(cp.lev[:cp.nf].astype(int), "one")
    return lp128.score(y, (cp.sg, cp.C, cp.plog, cp.meta, None), start, secs)


def wav(cp, path, t0=0.0, t1=None):
    import lp128, wave
    from scipy import signal
    y = lp128.ticks(cp.lev[:cp.nf].astype(int), "one")
    y = y[int(t0 * FS):int(t1 * FS) if t1 else None]
    z = signal.resample_poly(y - y.mean(), 441, 625)
    z = signal.sosfilt(signal.butter(2, 150, "high", fs=44100, output="sos"), z)
    z = np.int16(np.clip(z / np.abs(z).max() * 0.9, -1, 1) * 32767)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    w = wave.open(path, "wb")
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100); w.writeframes(z.tobytes()); w.close()


# ------------------------------------------------------------------ the compiler (and the model: it is exact)
RLEN = {"STP": 4, "PAGE": 2, "NOPW": 2, "NOPL": 1, "HI": 3, "FR": 3, "JV": 3, "ST": 3, "PTR": 4, "VOL": 4, "NX": 1, "RS": 1, "BANK": 1}


def rlen(kind):
    return next(v for k, v in RLEN.items() if kind.startswith(k))


class Compiler:
    PRE = (1, 1, 1, 0)              # a voice's pointer moves before (1) or after (0) its fetch in a frame
    RF = RF
    T = T

    def makecfg(self):
        return cfg()

    def init2(self):
        pass

    def cntbyte(self, N):
        return N

    def makemem(self, sg):
        return memory(sg)

    def sinfo(self, nt):
        return self.info[nt["s"]]

    def silpage(self, v):
        return SIL >> 8

    def rlen(self, kind):
        return rlen(kind)

    def __init__(self, pl, sym, nrows=None, verbose=True):
        self.pl, self.sym = pl, sym
        self.C = self.makecfg()
        self.sg = sg = lprt.song(self.C)
        self.memb, self.info, self.used = self.makemem(sg)
        self.M = np.zeros(65536, np.uint8)
        self.M[MAIN0:MAIN1] = np.frombuffer(self.memb, np.uint8)
        self.LT = leveltab(self.C)
        self.rows = sg["rows"][:nrows] if nrows else sg["rows"]
        self.vix = {v: i for i, v in enumerate(sg["vols"])}
        self.npages = (0xC000 - sym["STRM0"]) // 256
        self.limit = 256 - (pl.nchain + 3) - 2
        self.tabs = {}                              # (v, nat) -> index
        self.tabdata = []
        self.table(64, 64)
        nf = int(len(self.rows) * self.RF) + 400000
        self.lev = np.full(nf, 7, np.int8)
        self.plog = np.zeros((nf, 4), np.int64)
        self.meta = np.full((nf, 4, 2), -1, np.int64)
        self.meta[:, :, 1] = 0
        self.f = 0
        self.V = [dict(lo=0, hi=SIL >> 8, fr=0, st=128, ch=None, pend=False, pre=False) for _ in range(4)]
        self.jv = 129
        self.vt = (64, 64)
        self.ch = [None] * 4
        self.banks = [[bytearray()]]
        self.recs = []                              # (bank, page, pos, rec)
        self.last = None
        self.stats = {}
        # each note's volumes over its life
        self.life = {}
        cur = [None] * 4
        for ri, r in enumerate(self.rows):
            for c, n, v in r:
                if n is None:
                    if cur[c] is not None:
                        self.life[cur[c]].append(v)
                elif n < 0:
                    cur[c] = None
                else:
                    cur[c] = (ri, c)
                    self.life[cur[c]] = [v]
        self.init2()
        self.run()

    # ---- tables
    def table(self, v, nat):
        k = (64, 64) if v == nat else (v, nat)
        if k not in self.tabs:
            self.tabs[k] = len(self.tabs)
            self.tabdata.append(voltable(*k))
            assert len(self.tabs) <= 16, "volume tables"
        return k

    def taddr(self, k):
        t = self.tabs[k]
        return self.sym["VOL"] + 256 * (t // 8) + 64 * (t // 2 % 4) + (t & 1)

    # ---- the stream
    def held(self):
        f = self.f
        if getattr(self, "alog", None) is not None:
            self.heldf[f] = 1           # (for lpopt.py)
        self.lev[f] = self.hold
        if f:
            self.plog[f] = self.plog[f - 1]
            self.meta[f] = self.meta[f - 1]
        self.f += 1

    def put(self, rec):
        b, pg = len(self.banks) - 1, len(self.banks[-1]) - 1
        self.recs.append((b, pg, len(self.banks[-1][-1]), rec))
        self.banks[-1][-1] += bytes(self.rlen(rec[0]))
        k = re.sub(r"\d+$", "", rec[0])
        self.stats[k] = self.stats.get(k, 0) + 1
        self.held()

    def emit(self, kind, *args):
        if len(self.banks[-1][-1]) + self.rlen(kind) > self.limit:
            self.turn()
        rec = [kind, 0] + list(args)
        self.put(rec)
        self.last = rec

    def turn(self, final=False):
        n = self.pl.nchain
        if final or len(self.banks[-1]) == self.npages:
            for i in range(n):
                self.put(["RS%d" % i])
            rec = ["BANK%d" % (0 if final else len(self.banks))]
            self.recs.append((len(self.banks) - 1, 0, 253, rec))
            self.stats["BANK"] = self.stats.get("BANK", 0) + 1
            self.held()
            if not final:
                self.banks.append([bytearray()])
                self.restore()
        else:
            for i in range(n - 1):
                self.put(["NX%d" % i])
            self.put(["NXL"])
            self.banks[-1].append(bytearray())

    def restore(self):
        for c in range(3):
            v = self.V[c]
            self.emit("PTR%d" % c, v["lo"], v["hi"])
            self.emit("ST%d" % c, (v["st"] - 1) & 255)
            self.emit("FR%d" % c, v["fr"])
        v = self.V[3]
        self.emit("PTR3", v["lo"], v["hi"])
        self.emit("FR3", v["fr"])
        self.st3(v["st"])
        a = self.taddr(self.vt)
        self.emit("VOL", a & 255, a >> 8)
        self.emit("JV", self.jv)

    def st3(self, st):
        for i in range((len(self.pl.st3) + 3) // 4):
            self.emit("ST3_%d" % i, st)

    # ---- the voices
    def note_of(self, v):
        c = self.V[v]["ch"]
        return None if c is None else self.ch[c]

    def thr(self, v):
        V, nt = self.V[v], self.note_of(v)
        si = self.sinfo(nt)
        if si["loop"]:
            LS = si["base"] + si["loop"][0]
            if V["hi"] + 1 == (LS + si["loop"][1]) >> 8:
                return 65536, ("HI", LS >> 8)
            return 65536, ("PAGE",)
        E = si["base"] + si["n"]
        if V["hi"] >= E >> 8:
            return (E & 255) << 8, ("END",)
        return 65536, ("PAGE",)

    def due(self, v):
        V = self.V[v]
        if self.note_of(v) is None:
            return 1 << 30
        t, _ = self.thr(v)
        p = (V["lo"] << 8 | V["fr"]) - (65536 if V["pre"] else 0)
        if self.PRE[v]:
            return max(0, -((p - t) // V["st"]) - 1)
        if V["pend"]:
            return 0
        return max(0, -((p - t) // V["st"]))

    def act(self, v):
        V = self.V[v]
        _, a = self.thr(v)
        if a[0] == "PAGE":
            self.emit("PAGE%d" % v)
            V["hi"] += 1
        elif a[0] == "HI":
            self.emit("HI%d" % v, a[1])
            V["hi"] = a[1]
        else:
            self.silence(v)
            self.ch[V["ch"]] = None
            V["ch"] = None
        V["pend"] = False
        if self.PRE[v] and a[0] != "END":
            V["pre"] = True

    def silence(self, v):
        V = self.V[v]
        if V["hi"] != self.silpage(v):
            self.emit("HI%d" % v, self.silpage(v))
            V["hi"] = self.silpage(v)
        V["pend"] = V["pre"] = False

    def start(self, v, nt, lo, hi):
        """Voice v takes note nt at address hi:lo."""
        V = self.V[v]
        st = nt["step"]
        # (state is changed straight after its record: a bank switch between two records restores from it)
        self.emit("PTR%d" % v, lo, hi)
        V.update(lo=lo, hi=hi, ch=nt["c"], pend=False, pre=False)
        nt["voice"] = v
        if v < 3:
            if st != V["st"]:
                self.emit("ST%d" % v, (st - 1) & 255)
                V["st"] = st
        else:
            if st != V["st"]:
                V["st"] = st
                self.st3(st)
            self.voltab(nt)

    def voltab(self, nt):
        k = self.table(self.sg["vols"][nt["vix"]] if nt["needs"] else nt["nat"], nt["nat"])
        if k != self.vt:
            a = self.taddr(k)
            self.emit("VOL", a & 255, a >> 8)
            self.vt = k

    def free_plain(self, prefer=None):
        fr = [v for v in range(3) if self.V[v]["ch"] is None]
        if prefer in fr:
            return prefer
        return fr[0] if fr else None

    def row(self, r):
        prev = {}
        notes = []
        for c, n, v in self.rows[r]:
            nt = self.ch[c]
            if n is None:
                if nt is None:
                    continue
                nt["vix"] = self.vix[v]
                if v == 0:
                    self.drop(c)
                elif nt["voice"] == 3:
                    self.voltab(nt)
                elif nt["voice"] is None and v >= nt["thr"]:
                    w = self.free_plain()
                    if w is not None:
                        si = self.info[nt["s"]]
                        a = si["base"] + (nt["off"] >> 8)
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
            base = self.info[s]["base"]
            w = None
            if nt["needs"]:
                o = self.note_of(3)
                if o is None:
                    w = 3
                elif not o["needs"] and self.free_plain() is not None:
                    V3 = self.V[3]
                    self.V[3]["ch"] = None
                    self.start(self.free_plain(prev.get(o["c"])), o, V3["lo"], V3["hi"])
                    self.stats["moved"] = self.stats.get("moved", 0) + 1
                    w = 3
                elif v >= nt["thr"]:
                    w = self.free_plain(prev.get(c))
                    self.stats["loud"] = self.stats.get("loud", 0) + 1
                else:
                    self.stats["muted"] = self.stats.get("muted", 0) + 1
            else:
                w = self.free_plain(prev.get(c))
                if w is None and self.V[3]["ch"] is None:
                    w = 3
            if w is not None:
                self.start(w, nt, base & 255, base >> 8)
        for v in range(4):
            if self.V[v]["ch"] is None:
                self.silence(v)

    def drop(self, c, quiet=False):
        nt = self.ch[c]
        if nt is None:
            return
        if nt["voice"] is not None:
            self.V[nt["voice"]]["ch"] = None
            if not quiet:
                self.silence(nt["voice"])
        self.ch[c] = None

    # ---- frames
    def normal(self, N):
        f = self.f
        b = []
        for v in range(4):
            V = self.V[v]
            p = V["lo"] << 8 | V["fr"]
            acc = p + V["st"] * (np.arange(1, N + 1) if self.PRE[v] else np.arange(N))
            a = (V["hi"] << 8) | ((acc >> 8) & 255)
            if getattr(self, "alog", None) is not None:
                self.alog[f:f + N, v] = a           # (for lpopt.py: the address every voice reads in every frame)
                if getattr(self, "chlog", None) is not None:
                    self.chlog[f:f + N, v] = -1 if V["ch"] is None else V["ch"]
            b.append(self.M[a].astype(np.int64))
            nt = self.note_of(v)
            if nt is not None:
                c = nt["c"]
                si = self.sinfo(nt)
                if si.get("rate"):               # a resampled copy: where the original sample is
                    self.plog[f:f + N, c] = (self.sg["smp"][nt["s"]]["addr"] << 8) + si.get("src0", 0) + ((((a - si["base"]) << 8) | (acc & 255)) / si["rate"]).astype(np.int64)
                else:
                    self.plog[f:f + N, c] = ((self.sg["smp"][nt["s"]]["addr"] + a - si["base"]) << 8) | (acc & 255)
                self.meta[f:f + N, c, 0] = nt["n"]
                self.meta[f:f + N, c, 1] = nt["vix"]
            end = p + V["st"] * N
            if nt is not None:
                assert end < 2 * 65536
                if not self.PRE[v] and end >= 65536:
                    V["pend"] = True
            V["lo"], V["fr"], V["pre"] = (end >> 8) & 255, end & 255, False
        for c in range(4):
            nt = self.ch[c]
            if nt is None or nt["voice"] is not None:
                if nt is None:
                    self.meta[f:f + N, c, 0] = -1
                continue
            si = self.sinfo(nt)
            off = nt["off"] + nt["step"] * np.arange(N)
            if si["loop"]:
                ls, ll = si["loop"][0] << 8, si["loop"][1] << 8
                off = np.where(off >= ls + ll, ls + (off - ls) % ll, off)
                ok = np.ones(N, bool)
                nt["off"] = int(off[-1]) + nt["step"]
            else:
                ok = off < (si["n"] << 8)
                nt["off"] += nt["step"] * N
            self.plog[f:f + N, c] = np.where(ok, (self.sg["smp"][nt["s"]]["addr"] << 8) + off, 0)
            self.meta[f:f + N, c, 0] = np.where(ok, nt["n"], -1)
            self.meta[f:f + N, c, 1] = nt["vix"]
            if not ok[-1]:
                self.ch[c] = None
        self.mix(f, N, b)

    def mix(self, f, N, b):
        S = b[0] + b[1] + b[2] + self.tabdata[self.tabs[self.vt]][b[3]] + 1
        assert S.max() <= 253
        idx = np.concatenate([[self.jv], S[:-1]])
        self.lev[f:f + N] = self.LT[(idx - 1) // 2]
        self.jv = int(S[-1])
        self.f += N
        self.hold = int(self.lev[self.f - 1])
        if self.hold in self.pl.slip:
            self.lev[self.f - 1] += 1

    def run(self):
        nrows = len(self.rows)
        self.hold = int(self.LT[(self.jv - 1) // 2])       # (the level of the silence the player starts on)
        self.restore()
        self.f0 = self.f
        r = 0
        endt = self.f0 + int(nrows * self.RF) + int(FS / self.T)
        self.nwait = 0
        while True:
            while r < nrows and not self.rows[r]:
                r += 1                          # (a row with nothing in it needs no service)
            tgt = self.f0 + int(round(r * self.RF)) if r < nrows else endt
            N = min([max(0, tgt - self.f)] + [self.due(v) for v in range(4)])
            if N > 255:
                N -= 255 * ((N - 1) // 255)     # (the short wait first: the 255s that follow are one-byte records)
            if N > 0:
                if self.last[0] == "NOPW" and N == 255:
                    self.last[0] = "NOPL"
                    del self.last[1], self.banks[-1][-1][-1]
                else:
                    self.last[1] = self.cntbyte(N)
                self.normal(N)
            n0 = len(self.recs)
            for v in range(4):
                if self.due(v) == 0:
                    self.act(v)
            if self.f >= tgt:
                if r == nrows:
                    break
                self.row(r)
                r += 1
            if len(self.recs) == n0:
                self.emit("NOPW")
        for c in range(4):
            self.drop(c)
        self.turn(final=True)
        self.nf = self.f

    # ---- the images
    def fill(self, base):
        pass

    def images(self, code):
        sym, pl = self.sym, self.pl
        out = []
        base = bytearray(code) + bytes(0x4000 - len(code))
        o = sym["VTAB"] - 0x8000
        for k in range(125):
            a = sym["V"][self.LT[k]]
            base[o + 2 * k + 1:o + 2 * k + 3] = bytes([a & 255, a >> 8])
        self.fill(base)
        o = sym["VOL"] - 0x8000
        for k, t in self.tabs.items():
            a = self.taddr(k) - 0x8000
            for i in range(0, 64, 2):
                base[a + i] = self.tabdata[t][i]
        op = {n: 2 * i + getattr(self, "opbase", 0) for i, n in enumerate(pl.hnames)}
        imgs = [bytearray(base) for _ in self.banks]
        for b, pg, pos, rec in self.recs:
            by = bytes([op[rec[0]]] + [int(x) & 255 for x in rec[1:]])
            assert len(by) == rlen(rec[0])
            a = sym["STRM0"] - 0x8000 + 256 * pg + pos
            imgs[b][a:a + len(by)] = by
        return [bytes(i) for i in imgs]

"""What the player's build stands on: its constants, the stored bytes'
scaling, the start code, the disc, the emulator run.

lpt3.py is the program.  It generates the player's 6502 and drives the build;
lpt2.py compiles the song.  Both use this file:

  scale(), voltable(), leveltab()   a 7-bit stored sample -> the byte a voice
                                    adds; a volume table; sum -> level
  Seq                               straight-line code with its cycle count
  startblock()                      the last code run before the player: the
                                    display sync, the stack page filled with
                                    silence, and (on the shipped disc) the
                                    pips that let the listener pick the tick
  disc()                            the bank images, the loader, the .ssd
  emulate()                         the disc run in clkh; the ULA writes
"""
import json, os, re, subprocess, sys
import numpy as np

import lp128gen as G
import ssd
from song import FS

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
OUT = os.path.join(ROOT, "build", "lpt3")       # everything generated on the way to a disc
DATA = os.path.join(ROOT, "data")
BEEBASM = os.environ.get("BEEBASM", os.path.expanduser("~/elite-electron-tools/beebasm"))
CLKH = os.environ.get("CLKH", os.path.join(ROOT, "clkh", "build", "clkh"))
ROMS = os.environ.get("ELK_ROMS", os.path.expanduser("~/elite-electron-roms"))

ON, OFF = 0x32, 0x36            # &FE07: sound mode, and the mode a trip visits
NL = 15                         # output levels
F = 128                         # cycles a frame
MAIN0, MAIN1 = 0x0400, 0x8000   # main RAM's samples: from the end of the start code (below MAIN0) to MAIN1
PARK0 = 0x0200                  # main RAM from here to LOSPLIT is carried in the last bank until the loader has finished
LOSPLIT = 0x1E00
SIL = 0x0100                    # the main-RAM voices' silent page: the stack page, filled by the start code
NATIVE = {3: 59}                # the volume a sample is stored at (else 64)
DRUMS = (2, 4, 5)
BANKSMP = (1, 2)                # channel 0's samples: in the mixer's bank
BV = 1                          # the voice that fetches from the mixer's bank (channel 0)
FRAMES = {"A": dict(frame="frame-x23b.json", tab=(2, 3), fix=None),      # the ordinary frame: tables on voices 2 and 3
         "B": dict(frame="frame-drum.json", tab=(0, 2, 3), fix=2)}      # the drum frame: voice 2 at one sample a frame
SELPAD = 17                     # cycles from the display sync to the first pip: puts tick 0's cuts where the player's are


def trim():
    """The NOPs before the first frame that put the writes at the right phase after the display sync:
    build/lpt3/trim.json if a check has measured it, else the shipped data/lpt3-trim.json."""
    for f in (os.path.join(OUT, "trim.json"), os.path.join(DATA, "lpt3-trim.json")):
        if os.path.exists(f):
            return json.load(open(f))["dly"]
    return 0


# ------------------------------------------------------------------ the stored bytes
def scale(q7, v, nat, pre):
    """A 7-bit stored sample at volume v -> the byte a voice adds: twice a 5-bit value about 16.  pre: the gain
    (a voice clips at 1 / pre of full scale; the level table allows for it)."""
    return (2 * np.clip(np.round(16 + pre * (np.asarray(q7, float) - 64.0) * (15.75 / 63.5) * nat / 64.0 * v / nat), 0, 31)).astype(np.uint8)


def voltable(v, nat):
    """The table for volume v of a sample stored at volume nat: indexed by the stored byte (even, 0..62)."""
    q = np.arange(32)
    t = np.zeros(64, np.uint8)
    t[0::2] = 2 * np.clip(np.round(16 + (q - 16.0) * v / nat), 0, 31)
    return t


def leveltab(C, pre):
    """The sum of the four 5-bit values (0..124) -> the level (0..14): the tune's soft clip."""
    from song import clipcurve
    xf = clipcurve((np.arange(128) - 64.0) / pre, C)
    return np.clip(np.round((NL - 1) / 2 - (xf - 0.5) / 0.47 * (NL - 1) / 2), 0, NL - 1).astype(int)


# ------------------------------------------------------------------ code with its cycle count
class Seq:
    """Lines of assembler and the cycle (the emulator's stamp, see lp128gen.py) at which the next would start."""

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


# ------------------------------------------------------------------ the start code
def pickersrc():
    """The pips.  The player cuts one of the carrier's two ticks and cannot tell which is the high one, so this
    plays three pips cutting tick 0, waits about a second for SPACE, does the same on tick 1, and so on round;
    SPACE in a pause starts the player on the tick whose pips came before it.  Each pip follows its own display
    sync, so nothing here is timed to the cycle but the pip itself (32 cycles a carrier period, all of them at
    1 MHz: main RAM and the ULA).  It runs at &0130 in the stack page, which the start code then fills."""
    # (waits are PHA : PLA, 7 cycles in 2 bytes: the code must fit in 128 bytes)
    wait = lambda n: "    PHA : PLA\n" * ((n - 3 * (n % 2)) // 7) + "    BIT &70\n" * (n % 2) + "    NOP\n" * (((n - 3 * (n % 2)) % 7) // 2)
    assert all((7 * ((n - 3 * (n % 2)) // 7) + 3 * (n % 2) + 2 * (((n - 3 * (n % 2)) % 7) // 2)) == n for n in (SELPAD, 17))
    return """
ULA_MC = &FE07 : SON = &32 : SOFF = &36
pol = &7A : endv = &79 : pips = &78
ORG &0130
.sel
    LDA #0 : STA pol
.round
    LDA #3 : STA pips
.pip
    JSR vsync
""" + wait(SELPAD) + """    LDA pol : BEQ p0                 \\ (the other tick: 16 cycles later)
""" + wait(17) + """.p0
    LDA #SON : STA endv
    LDY #0
    LDX #17
.per
    LDA #SOFF : STA ULA_MC           \\ EVERY period is cut, starting at the same moment: on the tick that is low this
    LDA endv : STA ULA_MC            \\ start trims the tail of the high tick before it by a fixed amount, which must not
    BIT &70                          \\ change from period to period or the wrong tick is heard too.  The cut ends here
    LDA #SON : STA ULA_MC            \\ (shallow) or here, 16 cycles after it began (deep)
    NOP : BIT &70
    DEX
    BNE per
    LDA #SOFF : STA ULA_MC, X        \\ (X = 0: 7 cycles, so this period's cut starts with the others)
    LDA #SON : STA ULA_MC
    LDA endv : EOR #(SON EOR SOFF) : STA endv     \\ every 17 periods shallow and deep change over: a 919 Hz tone
    LDX #16
    NOP : BIT &70
    DEY
    BNE per
    DEC pips
    BNE pip
    LDA #8 : STA ULA_PG              \\ the keyboard
    LDY #0 : LDX #0
.poll
    LDA &BFFE : AND #8 : BNE picked  \\ SPACE
    DEX : BNE poll
    DEY : BNE poll
    LDA pol : EOR #1 : STA pol
    JMP round
.picked
    LDA pol : STA &7E
    JMP go2 + 4
.selend
ASSERT selend <= &01F0
ASSERT selend - sel <= 128
SAVE "build/lpt3/picker.bin", sel, selend
"""


def startblock(flag, picker=False):
    """Main RAM from &0200: the last thing run before the player, entered at &0200 with the mixer's bank number
    in &7F.  It puts flag in &7E (1: the player starts one tick later), synchronises to the display
    (src/vsync.asm), fills the stack page with silence and pages the player in.  The picker enters it after the
    flag is set, with its own choice in &7E.  Returns (the code, the picker's code or nothing)."""
    os.makedirs(OUT, exist_ok=True)
    v = open(os.path.join(ROOT, "src", "vsync.asm")).read()
    v = v[v.index("MACRO VLONGDLY"):] + "\n"
    for pad in range(0, 200, 4):                # (the SKIP before .vsync: until none of its delay loops crosses a page)
        src = ("ULA_ST = &FE00 : ULA_PG = &FE05 : ROMSEL = &F4 : vclr = &7D : VLONG = 39944\nORG &%04X\n.go2\n" % PARK0
               + "    LDA #%d : STA &7E\n    JSR vsync\n    LDX #0 : LDA #32\n.silf\n    STA &0100, X : INX : BNE silf\n" % flag
               + "    LDA #12 : STA ULA_PG : LDA &7F : STA ULA_PG\n    JMP &8000\n"
               + re.sub(r"SKIP \d+\n\.vsync", "SKIP %d\n.vsync" % pad, v) + ".vend\nASSERT vend <= go2 + 512\nSAVE \"build/lpt3/start.bin\", go2, vend\n"
               + (pickersrc() if picker else ""))
        open(os.path.join(OUT, "start.asm"), "w").write(src)
        r = subprocess.run([BEEBASM, "-i", "build/lpt3/start.asm"], cwd=ROOT, capture_output=True, text=True)
        if not r.returncode:
            rd = lambda n: open(os.path.join(OUT, n), "rb").read()
            return rd("start.bin"), rd("picker.bin") if picker else b""
    sys.exit(r.stdout + r.stderr)


# ------------------------------------------------------------------ the disc
def disc(cp, code, sym, flag, picker, path):
    """The bank images (the compiler's, and one more for the low part of main RAM: the start code, then samples),
    the loader assembled for them, and the disc.  Returns the number of banks."""
    imgs = cp.images(code)
    NPARK = (LOSPLIT - PARK0) // 256
    PARK = 0xC000 - 256 * NPARK                 # the parked memory is at the top of the last bank, the picker in the page below
    if sym["STRM0S"] + 256 * len(cp.banks[-1]) > PARK - (256 if picker else 0):
        imgs.append(bytearray(0x4000))
    sb, sel = startblock(flag, picker)
    assert len(sb) == cp.sblen and len(sel) <= 128
    imgs[-1] = bytearray(imgs[-1])
    imgs[-1][PARK - 256 - 0x8000:PARK - 256 - 0x8000 + len(sel)] = sel
    imgs[-1][PARK - 0x8000:] = sb + cp.gap + cp.memb[:LOSPLIT - MAIN0]
    open(os.path.join(OUT, "loader_cfg.asm"), "w").write(
        "NBANKS = %d\nPARK = &%04X\nNPARK = %d\nPARKTO = &%04X\nSBANK = &%04X\nBARG = &%04X\nNFIX = %d\nSELECT = %d\nSELLEN = %d\n" % (
            len(imgs), PARK, NPARK, PARK0, sym["sbank"], sym["STRM0S"] + 255, len(sym["MF"]), 1 if picker else 0, max(1, len(sel))))
    fx = [a - 0x8000 + 0x2000 for a in sym["MF"]]
    open(os.path.join(OUT, "loader_tab.asm"), "w").write(
        ".fixlo EQUB " + ", ".join("&%02X" % (a & 255) for a in fx) + "\n.fixhi EQUB " + ", ".join("&%02X" % (a >> 8) for a in fx) + "\n")
    r = subprocess.run([BEEBASM, "-i", "src/loader.asm"], cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        sys.exit(r.stdout + r.stderr)
    files = [("!BOOT", 0, 0, b"*RUN LTLOAD\r"), ("LTLOAD", 0x0900, 0x0900, open(os.path.join(OUT, "loader.bin"), "rb").read())]
    files += [("LTB%d" % i, 0x2000, 0x2000, bytes(im)) for i, im in enumerate(imgs)]
    files.append(("LTM", LOSPLIT, LOSPLIT, cp.memb[LOSPLIT - MAIN0:]))
    ssd.make(path, "LPT2", 3, files)
    return len(imgs)


# ------------------------------------------------------------------ the emulator
def emulate(path, secs, press=None):
    """Boots the disc in clkh (an Electron with the ElkSD128's seven banks of sideways RAM, filled with noise) and
    runs it for secs seconds; press: SPACE goes down at that time, for a fifth of a second.  Returns the 2 MHz
    cycle and the value of every write to &FE07."""
    log = os.path.join(OUT, "emu.log")
    cmd = [CLKH, "--rompath", ROMS, "--media", path, "--shiftbreak", "1000000", "--soundlog", log]
    if press is None:
        cmd += ["boot", str(secs)]
    else:
        cmd += ["boot", "%.3f" % press, "key", "SPACE", "down", "boot", "0.2", "key", "SPACE", "up", "boot", "%.3f" % (secs - press - 0.2)]
    subprocess.run(cmd, env=dict(os.environ, ELKSDLAYOUT="1", ELKSDDFS7="1", SWFILL="rand:7"), capture_output=True)
    global DIVIDER
    DIVIDER = [(int(l.split()[0]), int(l.split()[2], 16)) for l in open(log) if l.split()[1] == "6"]     # (the writes to &FE06, for check_picker)
    ev = np.array([(int(l.split()[0]), int(l.split()[2], 16)) for l in open(log) if l.split()[1] == "7"], np.int64)
    os.remove(log)
    return ev[:, 0], ev[:, 1]


def wav(cp, path, t0=0.0, t1=None):
    """The model's output as a 44.1 kHz file: what the ULA would put out, not what the speaker makes of it."""
    import wave
    from scipy import signal
    import lpref
    y = lpref.ticks(cp.lev[:cp.nf].astype(int))
    y = y[int(t0 * FS):int(t1 * FS) if t1 else None]
    z = signal.resample_poly(y - y.mean(), 441, 625)
    z = signal.sosfilt(signal.butter(2, 150, "high", fs=44100, output="sos"), z)
    z = np.int16(np.clip(z / np.abs(z).max() * 0.9, -1, 1) * 32767)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    w = wave.open(path, "wb")
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100); w.writeframes(z.tobytes()); w.close()

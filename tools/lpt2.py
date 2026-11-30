"""The compiler: the song turned into sample memory and a stream of event
records, by running an exact model of the player.

The player (lpt3.py generates it) can only add a step to each voice's
fraction and increment its pointer's low byte.  Everything else is an EVENT:
a pointer's page, a new note, a volume table, a loop's wrap, a change of
frame.  The compiler walks the tune row by row with the player's whole state
in hand, runs the model forward to the next thing that needs doing, and
emits a record for it.  Each record is obeyed in one HELD frame, in which the
last level is repeated and no pointer moves.

A record is [op][count][argument]: the count is the frames until the next
record (0: another in the next frame).  A record of a kind is named with its
frame's letter in front (APAGE2, BLO0 ...), because each frame has its own
handlers.

  PAGEv   [op][n]       voice v's pointer on to its next page
  NOPW    [op][n]       nothing: only the wait
  LOv HIv [op][n][x]    a byte of voice v's pointer
  FRv STv [op][n][x]    its fraction; its step (less the carry its add meets)
  VLOv VHIv [op][n][x]  a byte of the address of its volume table
  JV      [op][n][x]    the sum that picks the variant: sent first on a
                        change of frame, and from then on the held frames
                        are the new frame's
  NXA NXB NXC  [op]     the stream's readers on to the next page (three
                        records, one for each of the reader's three fetches)
  RSA RSB RSC  [op]     the readers back to the bank's first page
  BANK    [op][0][b]    the next stream bank (the loader fills b in)

Voices and channels.  Channel 0 (the lead and one drum) is always voice 1,
whose samples are in the mixer's bank.  The other three channels share
voices 0, 2 and 3, and which frame runs depends on what they hold: all three
tonal, the ordinary frame A (two volume tables); a drum among them, the drum
frame B (the drum on the fixed-rate voice, tables on all three).

Pitch.  A held frame moves no pointer, so a note would play flat by the share
of held frames in its life.  Each note's step is raised to make up for that:
by the factor data/lpt3-pmap.json gives for it (a note is named
"row,channel"), or by PITCH if it is not there.  pitchmap() measures the
factors from a pass.

The model is exact: lev[] is the level of every frame as the player will play
it, and lpt3.py --check compares it with the emulator trip by trip.  plog and
meta record where each channel is in its original sample in every frame, for
the reference (lpref.py); with log=True the address every voice reads in
every frame is kept too, for lpopt.py.
"""
import json, math, os, re
import numpy as np
from scipy import signal

import lpt, song
from lpt import MAIN0, MAIN1, SIL, NATIVE, DRUMS, BANKSMP, BV, FRAMES
from song import PAULA

RF = 2500                       # frames a row
PITCH = 1.0092                  # the step correction for a note the pitch map does not have: the tune's average
PMAPFILE = os.path.join(lpt.DATA, "lpt3-pmap.json")
USEDFILE = os.path.join(lpt.DATA, "lpt3-used.json")     # {sample: the bytes of it the tune ever reads}: the rest is not stored (lpcov.py)
MUTE_TONAL, MUTE_DRUM = 40, 20  # a note that cannot have a table is played as stored if its volume is at least this, else not at all
# The pad chords need three notes at reduced volume, and the ordinary frame has two tables.  Two more copies of
# the pad, with the volumes in the bytes, are played on the plain voice:
COPYA, COPYV = 32, 48           # the pad's attack and first row at volume 32, then one turn of its loop at 48 ...
COPYR = 0.45439                 # ... stored at this much of the pad's rate: where the notes that use it step nearest to whole numbers
FADE, FADEP = [0, 7, 16, 24, 32, 40, 48, 56], 381      # the fade-in chord's third note (these volumes row by row, at this period) ...
FADER = 0.43749                 # ... from its second row on, the fade in the bytes, at this much of the pad's rate
RLEN = {"PAGE": 2, "NOPW": 2, "NX": 1, "RS": 1}         # a record's bytes (else 3)
BURST = 4                       # held frames in a run of at least this many are a stall, not a change of pitch


class Compiler:
    """Compiler(pl, sym): pl the player (lpt3.Player), sym its symbols.  nrows: only the first rows of the song.
    opt: lpopt.py's file of stored bytes (None: the values computed here, at the gain pre).  pmap: the pitch map.
    whole: every sample whole and no fade-in copy (lpcov.py --whole).  log: keep the read log."""

    def __init__(self, pl, sym, nrows=None, opt=None, pre=3.0, pmap=PMAPFILE, whole=False, log=False):
        self.pl, self.sym, self.pre = pl, sym, pre
        self.pmap = json.load(open(pmap)) if pmap and os.path.exists(pmap) else {}
        self.keep = {} if whole else json.load(open(USEDFILE))
        self.fader = 0 if whole else FADER
        self.C = song.Cfg
        self.sg = sg = song.song(self.C)
        self.rows = sg["rows"][:nrows] if nrows else sg["rows"]
        self.vix = {v: i for i, v in enumerate(sg["vols"])}
        self.npages = (0xC000 - sym["STRM0S"]) // 256        # stream pages a bank
        self.limit = 250                                    # bytes of a stream page used
        self.tabs, self.tabdata, self.opttab = {}, [], None # volume tables: (v, nat) -> index; their bytes
        self.table(64, 64)
        self.LT = lpt.leveltab(self.C, pre)
        # ---- memory: M is the Electron's, as the mixer sees it
        self.makemem(sg)
        self.M = M = np.zeros(65536, np.uint8)
        M[MAIN0:MAIN1] = np.frombuffer(self.memb, np.uint8)
        M[MAIN0 - len(self.gap):MAIN0] = np.frombuffer(self.gap, np.uint8)
        M[self.SILB:self.SILB + len(self.bmem)] = np.frombuffer(bytes(self.bmem), np.uint8)
        M[SIL:SIL + 256] = 32
        if opt:                                             # lpopt.py's result: every sample byte, the volume tables, the level table
            z = np.load(opt)
            fixed = np.ones(65536, bool)
            for si in list(self.info.values()) + list(self.binfo.values()) + [self.copy]:
                fixed[si["base"]:si["base"] + si["n"]] = False
            fixed[SIL:SIL + 256] = False
            assert (z["M"][fixed] == M[fixed]).all(), "%s is not for this layout of the samples" % opt
            M[~fixed] = z["M"][~fixed]
            M[SIL:SIL + 256] = 32
            self.bmem = bytearray(M[self.SILB:self.SILB + len(self.bmem)].tobytes())
            self.memb = M[MAIN0:MAIN1].tobytes()
            self.gap = M[MAIN0 - len(self.gap):MAIN0].tobytes()
            self.opttab = z["TAB"]
            self.tabdata[0] = self.opttab[0].astype(np.uint8)
            self.LT = z["LT"].astype(int)
        # ---- the model's state
        nf = int(len(self.rows) * RF) + 400000
        self.lev = np.full(nf, 7, np.int8)                  # the level of every frame
        self.plog = np.zeros((nf, 4), np.int64)             # each channel's position (see normal())
        self.meta = np.full((nf, 4, 2), -1, np.int64)       # each channel's (note or -1, volume index)
        self.meta[:, :, 1] = 0
        self.alog = None
        if log:
            self.alog = np.zeros((nf, 4), np.int32)         # the address each voice reads
            self.tlog = np.full((nf, 4), -1, np.int8)       # the volume table it goes through (-1: none)
            self.heldf = np.zeros(nf, np.int8)              # 1: a held frame
            self.svcf = np.zeros(nf, np.int8)               # 1 or 2: a held frame follows this one, in frame A or B
        self.f = 0                                          # the frame the model has reached
        self.jv = 129                                       # the sum that picks the variant (twice the four values' sum, plus 1)
        self.ch = [None] * 4                                # each channel's note
        self.Vm = {m: [dict(lo=0, hi=SIL >> 8, fr=0, st=128, ch=None, pend=False) for _ in range(4)] for m in FRAMES}
        self.vtm = {m: {c: (64, 64) for c in pl.frames[m].tab} for m in FRAMES}
        for m in FRAMES:                                     # (each frame has its own voices' state)
            self.Vm[m][BV]["hi"] = self.SILB >> 8
            if pl.frames[m].fix is not None:
                self.Vm[m][pl.frames[m].fix]["st"] = 256
        self.frame, self.V = "B", self.Vm["B"]
        self.banks = [[bytearray()]]                        # the stream: banks of pages
        self.recs = []                                      # (bank, page, offset, record)
        self.last = None
        self.stats = {}
        self.pseg, self.plife, self.hfr = {}, {}, []        # for pitchmap()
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
        self.run()

    # ---- the samples
    def makemem(self, sg):
        """The mixer's bank: a silent page, then channel 0's samples.  Main RAM from the end of the start code to
        &7FFF: the pad's two pre-scaled copies, then the other samples."""
        lm = np.frombuffer(sg["mem"], np.uint8)
        sc = lambda q7, v: lpt.scale(q7, v, v, self.pre).tobytes()
        self.SILB = SMPB = self.sym["SMPB"]
        bm, self.binfo = bytearray([32] * 256), {}
        for s in BANKSMP:
            sm = sg["smp"][s]
            a = sm["addr"] - song.Cfg.base
            self.binfo[s] = dict(base=SMPB + len(bm), n=sm["n"], loop=None, nat=64)
            bm += sc(lm[a:a + sm["n"]], 64)
        assert len(bm) <= 0xC000 - SMPB, "the mixer's bank: samples %d bytes, room for %d" % (len(bm), 0xC000 - SMPB)
        self.bmem = bm
        # ---- the pad's copy: its attack and the rest of the first row at volume COPYA, then a turn of the loop at COPYV
        sm = sg["smp"][3]
        a, (ls, ll) = sm["addr"] - song.Cfg.base, sm["loop"]
        q = lm.astype(float) - 64.0
        lc = int(round(ll * COPYR))                             # the copy's loop: a whole number of bytes
        g = math.gcd(lc, ll)
        y = signal.resample_poly(np.concatenate([q[a:a + ls]] + [q[a + ls:a + ls + ll]] * 3), lc // g, ll // g)
        rate = lc / ll
        pre = int(round(RF * 243 * rate / 256))                 # the first row, at the pitch the copy is for
        n = pre + int(round(ll * rate))
        copy = sc(64.0 + y[:pre], COPYA) + sc(64.0 + y[pre:n], COPYV)
        # ---- the fade's copy: each row at its volume, then a turn of the loop at the last.  The note starts on it a
        # row late, where the fade leaves silence.
        copyb = b""
        if self.fader:
            exb = PAULA / FADEP * sm["ratio"] / sg["FM"]        # stored bytes of the pad a frame, for that note
            ok = [k * RF * exb for k in range(len(FADE) + 1)]
            src = np.concatenate([q[a:a + ls]] + [q[a + ls:a + ls + ll]] * 4)
            lcb = int(round(ll * self.fader))
            g = math.gcd(lcb, ll)
            o1 = int(round(ok[1]))
            yb = signal.resample_poly(src[o1:int(ok[len(FADE)]) + 2 * ll], lcb // g, ll // g)
            rb = lcb / ll
            cut = [int(round((ok[k] - o1) * rb)) for k in range(1, len(FADE) + 1)]
            for k in range(1, len(FADE)):
                copyb += sc(64.0 + yb[cut[k - 1]:cut[k]], FADE[k])
            copyb += sc(64.0 + yb[cut[-1]:cut[-1] + lcb], FADE[-1])
        # ---- the layout
        self.sblen = len(lpt.startblock(0)[0])
        g0 = lpt.PARK0 + self.sblen
        img = bytearray(copy + copyb)
        self.copy = dict(base=g0, n=n, ls=pre, loop=None, nat=COPYV, wrap=True, rate=rate)
        if self.fader:
            self.copyb = dict(base=g0 + len(copy), n=len(copyb), ls=cut[-1], loop=None, nat=FADE[-1], wrap=True, rate=rb, src0=o1 << 8)
        self.info = {}
        for s in (3, 6, 4, 5, 2):
            sm = sg["smp"][s]
            a = sm["addr"] - song.Cfg.base
            nat = NATIVE.get(s, 64)
            n = sm["loop"][0] + sm["loop"][1] if sm["loop"] else min(sm["n"], self.keep.get(str(s), 1 << 20))
            self.info[s] = dict(base=g0 + len(img), n=n, loop=sm["loop"], nat=nat)
            if sm["loop"]:                                      # (a loop: the pointer is set back as it passes the end)
                self.info[s].update(wrap=True, ls=sm["loop"][0])
            img += sc(lm[a:a + n], nat)
        end = g0 + len(img)
        assert end <= MAIN1, "main RAM: the samples end at &%04X" % end
        img += bytes([32] * (MAIN1 - end))
        self.gap = bytes(img[:MAIN0 - g0])                      # (samples in what the start code leaves of its two pages)
        self.memb = bytes(img[MAIN0 - g0:])
        self.free_main = MAIN1 - end

    def sinfo(self, nt):
        """Where note nt's sample is stored."""
        if nt.get("copy"):
            return self.copyb if nt["copy"] == "B" else self.copy
        return self.binfo[nt["s"]] if nt["c"] == 0 else self.info[nt["s"]]

    # ---- volume tables
    def table(self, v, nat):
        k = (64, 64) if v == nat else (v, nat)
        if k not in self.tabs:
            self.tabs[k] = len(self.tabs)
            assert len(self.tabs) <= 16, "volume tables"
            self.tabdata.append(lpt.voltable(*k) if self.opttab is None else self.opttab[len(self.tabs) - 1].astype(np.uint8))
        return k

    def taddr(self, k):
        t = self.tabs[k]
        return self.sym["VOL"] + 256 * (t // 8) + 64 * (t // 2 % 4) + (t & 1)

    # ---- the stream
    def rlen(self, kind):
        return next((v for k, v in RLEN.items() if kind[1:].startswith(k)), 3)

    def held(self):
        f = self.f
        self.hfr.append(f)
        if self.alog is not None:
            self.heldf[f] = 1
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
        kind = self.frame + kind
        if len(self.banks[-1][-1]) + self.rlen(kind) > self.limit:
            self.turn()
        rec = [kind, 0] + list(args)
        self.put(rec)
        self.last = rec

    def turn(self, final=False):
        """The stream's next page, or its next bank."""
        if final or len(self.banks[-1]) == self.npages:
            for n in ("RSA", "RSB", "RSC"):
                self.put([self.frame + n])
            self.recs.append((len(self.banks) - 1, 0, 253, [self.frame + "BANK", 0, 0]))
            self.stats["BANK"] = self.stats.get("BANK", 0) + 1
            self.held()
            if not final:
                self.banks.append([bytearray()])
        else:
            for n in ("NXA", "NXB", "NXC"):
                self.put([self.frame + n])
            self.banks[-1].append(bytearray())

    # ---- the voices
    @property
    def md(self):
        return self.pl.frames[self.frame]

    def note_of(self, v):
        c = self.V[v]["ch"]
        return None if c is None else self.ch[c]

    def silpage(self, v):
        return (self.SILB if v == BV else SIL) >> 8

    def stv(self, v, st):
        """A step's operand: the step less the carry its add meets (with a carry in, 255 + 1 is exactly one sample)."""
        cin = self.md.cin[v]
        assert 0 < st <= 255 + cin, (self.frame, v, st)
        return st - cin

    def settab(self, v, k, force=False):
        if k != self.vtm[self.frame][v] or force:
            a = self.taddr(k)
            self.emit("VLO%d" % v, a & 255)
            self.emit("VHI%d" % v, a >> 8)
            self.vtm[self.frame][v] = k

    def voltab(self, nt):
        self.settab(nt["voice"], self.table(self.sg["vols"][nt["vix"]] if nt["needs"] else nt["nat"], nt["nat"]))

    def restore(self):
        """The song's start: every state byte of both frames (the second time round must start as the first did)."""
        for m in ("B", "A"):
            self.frame, self.V = m, self.Vm[m]
            self.emit("JV", self.jv)
            for c in range(4):
                v = self.V[c]
                self.emit("LO%d" % c, v["lo"])
                self.emit("HI%d" % c, v["hi"])
                if c != self.md.fix:
                    self.emit("ST%d" % c, self.stv(c, v["st"]))
                    self.emit("FR%d" % c, v["fr"])
            for c in self.md.tab:
                self.settab(c, self.vtm[m][c], force=True)

    def thr(self, v):
        """(the pointer value, low byte and fraction, at which voice v next needs an event; the event)"""
        si = self.sinfo(self.note_of(v))
        E = si["base"] + si["n"]
        if self.V[v]["hi"] >= E >> 8:
            return (E & 255) << 8, ("WRAP", E) if si.get("wrap") else ("END",)
        return 65536, ("PAGE",)

    def due(self, v):
        """Frames until voice v needs an event."""
        V = self.V[v]
        if self.note_of(v) is None:
            return 1 << 30
        if V["pend"]:
            return 0
        return max(0, -(((V["lo"] << 8 | V["fr"]) - self.thr(v)[0]) // V["st"]))

    def act(self, v):
        """Voice v's event: its next page, its loop's wrap, or its sample's end."""
        V = self.V[v]
        a = self.thr(v)[1]
        if a[0] == "PAGE":
            self.emit("PAGE%d" % v)
            V["hi"] += 1
        elif a[0] == "WRAP":
            si = self.sinfo(self.note_of(v))
            new = si["base"] + si["ls"] + ((V["hi"] << 8 | V["lo"]) - a[1])
            if V["lo"] != new & 255:
                self.emit("LO%d" % v, new & 255)
                V["lo"] = new & 255
            self.emit("HI%d" % v, new >> 8)
            V["hi"] = new >> 8
            self.stats["wrap"] = self.stats.get("wrap", 0) + 1
        else:
            self.silence(v)
            self.ch[V["ch"]] = None
            V["ch"] = None
        V["pend"] = False

    def silence(self, v):
        self.pclose(v)
        V = self.V[v]
        if V["hi"] != self.silpage(v):
            self.emit("HI%d" % v, self.silpage(v))
            V["hi"] = self.silpage(v)
        V["pend"] = False

    def start(self, v, nt, lo, hi):
        """Voice v takes note nt at address hi:lo."""
        V, md = self.V[v], self.md
        if V["lo"] != lo:
            self.emit("LO%d" % v, lo)
            V["lo"] = lo
        if V["hi"] != hi:
            self.emit("HI%d" % v, hi)
            V["hi"] = hi
        V.update(ch=nt["c"], pend=False)
        nt["voice"] = v
        self.pclose(v)
        self.pseg[v] = (nt, self.f)
        if v == md.fix:
            assert nt["step"] == 256
        else:
            st = min(nt["step"], 255 + md.cin[v])       # (a voice with no carry into its add cannot step a whole sample)
            if st != nt["step"]:
                self.stats["flat"] = self.stats.get("flat", 0) + 1
            if st != V["st"]:
                self.emit("ST%d" % v, self.stv(v, st))
                V["st"] = st
        if v in md.tab:
            self.voltab(nt)

    def drop(self, c, quiet=False):
        nt = self.ch[c]
        if nt is None:
            return
        if nt["voice"] is not None:
            self.V[nt["voice"]]["ch"] = None
            if not quiet:
                self.silence(nt["voice"])
        self.ch[c] = None

    def free(self, vs, prefer=None):
        fr = [v for v in vs if self.V[v]["ch"] is None]
        return prefer if prefer in fr else (fr[0] if fr else None)

    def plain(self):
        """The voices of this frame that have no table and are not channel 0's or the fixed-rate one."""
        return [c for c in range(4) if c != BV and c != self.md.fix and c not in self.md.tab]

    def choose(self, nt, v, prev=None):
        """The voice for note nt (volume v now) in this frame, or None; may move a note that needs no table."""
        md = self.md
        if nt["c"] == 0:
            return BV
        drum = nt["s"] in DRUMS
        main = [c for c in range(4) if c != BV and c != md.fix]
        tabv = [c for c in main if c in md.tab]
        plain = self.plain()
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
                self.move(o[0], self.free(plain))
                return o[0]
            if nt["s"] == 3 and nt["life"][-1] == COPYV and nt["life"][0] == COPYA and self.free(plain) is not None:
                # the third note of a pad chord that settles at volume 48: the pre-scaled copy, on the plain voice
                self.oncopy(nt, True, self.copy)
                self.stats["copy"] = self.stats.get("copy", 0) + 1
                return self.free(plain)
            if v >= nt["thr"] and self.free(plain) is not None:
                self.stats["loud"] = self.stats.get("loud", 0) + 1
                return self.free(plain)
            if self.fader and nt["s"] == 3 and nt["life"][:len(FADE)] == FADE and abs(nt["ex"] / (PAULA / FADEP * self.sg["smp"][3]["ratio"] / self.sg["FM"] * 256) - 1) < 1e-6:
                nt["defer"] = True                  # (row(): it starts on the fade's copy when its volume first rises)
                return None
            self.stats["muted"] = self.stats.get("muted", 0) + 1
            return None
        if drum:
            w = self.free(exact(tabv), prev)
            if w is None and self.free(plain) is not None:
                o = [t for t in tabv if not self.note_of(t)["needs"] and self.note_of(t)["s"] not in DRUMS]
                if o:
                    self.move(o[0], self.free(plain))
                    return o[0]
            return w if w is not None else self.free(main)
        w = self.free(plain, prev)
        return w if w is not None else self.free(tabv, prev)

    def move(self, t, w):
        """The note on table voice t (it needs no table) goes on at voice w."""
        ot, V = self.note_of(t), self.V[t]
        V["ch"] = None
        self.start(w, ot, V["lo"], V["hi"])
        self.stats["moved"] = self.stats.get("moved", 0) + 1

    def oncopy(self, nt, which, si):
        nt.update(copy=which, step=int(round(nt["ex"] * si["rate"] * nt["corr"])), needs=False)
        nt["ex"] *= si["rate"]

    def switch(self, m):
        """To frame m: its JV record first (the held frames are then its own), then the sounding notes onto its voices."""
        old = [(nt, dict(self.V[nt["voice"]])) for nt in self.ch if nt is not None and nt["voice"] is not None]
        for nt, _ in old:
            self.V[nt["voice"]]["ch"] = None
            nt["voice"] = None
        if len(self.banks[-1][-1]) + 3 > self.limit:
            self.turn()                         # (a page or bank turn is the old frame's business: before the JV record)
        self.frame, self.V = m, self.Vm[m]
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
            if n is None:                       # a change of volume
                if nt is None:
                    continue
                nt["vix"] = self.vix[v]
                if v == 0:
                    self.drop(c)
                elif nt["voice"] is not None and nt["voice"] in self.md.tab:
                    self.voltab(nt)
                elif nt["voice"] is None and nt.get("defer") and self.free(self.plain()) is not None:
                    nt.pop("defer")
                    self.oncopy(nt, "B", self.copyb)
                    self.start(self.free(self.plain()), nt, self.copyb["base"] & 255, self.copyb["base"] >> 8)
                    self.stats["fade"] = self.stats.get("fade", 0) + 1
            elif n < 0:
                self.drop(c)
            elif max(self.life[(r, c)]) == 0:
                # a note that is silent for its whole life (the tune uses these to cut a channel): it only ends what was there
                if nt is not None:
                    self.drop(c)
                self.stats["silent"] = self.stats.get("silent", 0) + 1
            else:
                prev[c] = nt["voice"] if nt else None
                self.drop(c, quiet=True)
                notes.append((c, n, v))
        # which frame the row needs: all of channels 1-3 tonal -> A; a drum there -> B; else as it is
        kind = {}
        for c in (1, 2, 3):
            if self.ch[c] is not None:
                kind[c] = self.ch[c]["s"] in DRUMS
        for c, n, v in notes:
            if c:
                kind[c] = self.sg["notes"][n][0] in DRUMS
        tonal = sum(1 for d in kind.values() if not d)
        want = "A" if tonal == 3 else ("B" if any(kind.values()) else self.frame)
        if want != self.frame:
            self.switch(want)
            prev = {}
        for c, n, v in notes:
            s, p, _ = self.sg["notes"][n]
            nat = NATIVE.get(s, 64)
            life = self.life[(r, c)]
            nt = dict(c=c, s=s, n=n, nat=nat, vix=self.vix[v], step=song.step16(self.sg, s, p), voice=None, off=0, key=(r, c), life=life,
                      needs=any(x != nat for x in life if x > 0) or life[0] == 0, thr=MUTE_DRUM if s in DRUMS else MUTE_TONAL)
            nt["ex"] = PAULA / p * self.sg["smp"][s]["ratio"] / self.sg["FM"] * 256         # the exact step
            nt["corr"] = self.pmap.get("%d,%d" % (r, c), PITCH)
            if nt["step"] < 256 and nt["corr"] != 1.0:
                nt["step"] = min(255, int(round(nt["ex"] * nt["corr"])))
            self.ch[c] = nt
            w = self.choose(nt, v, prev.get(c))
            if w is not None:
                base = self.sinfo(nt)["base"]
                self.start(w, nt, base & 255, base >> 8)
        for v in range(4):
            if self.V[v]["ch"] is None:
                self.silence(v)

    # ---- frames
    def normal(self, N):
        """N frames with no event."""
        f = self.f
        b = []
        for v in range(4):
            V = self.V[v]
            p = V["lo"] << 8 | V["fr"]
            acc = p + V["st"] * np.arange(N)
            a = (V["hi"] << 8) | ((acc >> 8) & 255)
            if self.alog is not None:
                self.alog[f:f + N, v] = a
            b.append(self.M[a].astype(np.int64))
            nt = self.note_of(v)
            if nt is not None:
                c = nt["c"]
                si = self.sinfo(nt)
                orig = self.sg["smp"][nt["s"]]["addr"]
                if si.get("rate"):               # a resampled copy: where the pad itself would be
                    self.plog[f:f + N, c] = (orig << 8) + si.get("src0", 0) + ((((a - si["base"]) << 8) | (acc & 255)) / si["rate"]).astype(np.int64)
                else:
                    self.plog[f:f + N, c] = ((orig + a - si["base"]) << 8) | (acc & 255)
                self.meta[f:f + N, c, 0] = nt["n"]
                self.meta[f:f + N, c, 1] = nt["vix"]
            end = p + V["st"] * N
            if nt is not None:
                assert end < 2 * 65536
                if end >= 65536:
                    V["pend"] = True
            V["lo"], V["fr"] = (end >> 8) & 255, end & 255
        for c in range(4):                      # a note with no voice is followed all the same: the reference has it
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
        # the mix: each frame's level
        md = self.md
        if self.alog is not None:
            for c in md.tab:
                self.tlog[f:f + N, c] = self.tabs[self.vtm[self.frame][c]]
            self.svcf[f + N - 1] = 1 + "AB".index(self.frame)
        S = np.ones(N, np.int64)
        for c in range(4):
            S = S + (self.tabdata[self.tabs[self.vtm[self.frame][c]]][b[c]] if c in md.tab else b[c])
        assert S.max() <= 253
        self.lev[f:f + N] = self.LT[(S - 1) // 2]
        self.jv = int(S[-1])
        self.f += N
        self.hold = int(self.lev[self.f - 1])   # the held frames that follow repeat this level ...
        if self.hold in md.slip:
            self.lev[self.f - 1] += 1           # ... and the frame that leaves for them plays one up (see lpt3.Frame.build)

    def run(self):
        nrows = len(self.rows)
        self.hold = int(self.LT[(self.jv - 1) // 2])        # (the level of the silence the player starts on)
        self.restore()
        self.f0 = self.f                        # the first frame after the start's records
        r = 0
        endt = self.f0 + int(nrows * RF) + int(song.FS / self.C.T)
        while True:
            while r < nrows and not self.rows[r]:
                r += 1                          # (a row with nothing in it needs no event)
            tgt = self.f0 + int(round(r * RF)) if r < nrows else endt
            N = min([max(0, tgt - self.f)] + [self.due(v) for v in range(4)])
            if N > 255:
                N -= 255 * ((N - 1) // 255)     # (the short wait first)
            if N > 0:
                self.last[1] = N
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

    # ---- pitch: the held frames in each note's life
    # A lone held frame (a page step, a volume change) comes every few ms and lowers the pitch of everything sounding.
    # A RUN of them (a row's note starts) is a stall of a millisecond or two: a jump in phase, not a change of pitch,
    # so only runs shorter than BURST count towards a note's pitch.
    def pclose(self, v):
        if v in self.pseg:
            nt, f0 = self.pseg.pop(v)
            self.plife.setdefault(nt["key"], [[], nt])[0].append((f0, self.f))

    def pitchmap(self):
        """({note: the factor its step wants}, two lines on this pass's pitch errors in cents, weighted by each
        note's length x volume).  Also sets perr: a tuple for each note (lptune.py)."""
        for v in list(self.pseg):
            self.pclose(v)
        hf = np.array(self.hfr, np.int64)
        lone = np.zeros(self.f + 2)
        for r in np.split(hf, np.flatnonzero(np.diff(hf) != 1) + 1):
            if len(r) < BURST:
                lone[r] = 1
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
            self.perr.append((r, ch, nt["s"], st, nt["ex"], h / n, n, max(nt["life"]), e))
        c, w = np.array(c), np.array(w, float)
        o = np.argsort(c)
        cw = np.cumsum(w[o]) / w.sum()
        q = lambda p: c[o][min(np.searchsorted(cw, p), len(c) - 1)]
        per = {}
        for p in self.perr:
            if p[2] not in DRUMS and p[6] * p[7] > 0:
                per.setdefault(p[2], []).append((p[8], p[6] * p[7]))
        line2 = "   by sample (rms, share of note time): " + ", ".join("%d: %.1f (%.0f%%)" % (
            k, np.sqrt(np.average([x[0] ** 2 for x in v], weights=[x[1] for x in v])), 100 * sum(x[1] for x in v) / w.sum()) for k, v in sorted(per.items()))
        return out, "tonal notes' pitch between stalls, cents: mean %+.1f, rms %.1f, 5%% %+.1f, 95%% %+.1f, worst %+.1f; lone held frames %.2f%%, in stalls %.2f%%\n%s" % (
            np.average(c, weights=w), np.sqrt(np.average(c ** 2, weights=w)), q(0.05), q(0.95), c[w > 0][np.argmax(np.abs(c[w > 0]))],
            100 * lone.sum() / self.f, 100 * (len(hf) - lone.sum()) / self.f, line2)

    # ---- the images
    def images(self, code):
        """The banks: the mixer's (its code, the level tables, the volume tables, channel 0's samples), then the
        stream's (the handlers' stream-bank halves, then the records)."""
        code0, code1 = code
        sym, pl = self.sym, self.pl
        m = bytearray(code1)
        for md in FRAMES:                        # sum -> the variant's address: normal frames, held frames with more to come, the last held frame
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

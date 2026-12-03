#!/usr/bin/env python3
"""The optimiser: chooses the stored sample bytes so that what the player
plays is nearest to an Amiga 500.

The compiler's model gives the address every voice reads in every frame, so
the level of every frame is a known function of the stored bytes.  The search
moves bytes one 5-bit step at a time and keeps what lowers the error.  The
level table and the volume tables are fixed.

  reference   what Paula would hold at the player's own positions: the
              high-passed samples at the MOD's rate, each value held until
              the next, at the written volumes, four channels summed.  Each
              16 us tick is the exact mean of the hold over the tick.
              Low-passed at LP Hz (the frame rate carries nothing above
              7.8 kHz) and taken at each frame's instant.  One gain and one
              offset map it to levels, fitted on the bytes as computed over
              the frames within FIT levels of rest.
  frequency   the error is weighted by the Electron's measured response
              (data/response.json) and the ear's A-weighting.
  time        each frame's error is divided by the weighted reference's
              amplitude around it (a PWIN s window, floored PFLOOR of the
              tune's mean): a quiet passage counts as much as a loud one.
  trust       a byte stays within DMAX steps of its computed value.  In each
              BLK bytes of a sample the changes sum to at most DC, and the
              energy and the difference energy stay between the computed
              bytes' and ETOL dB above.  FROZEN samples keep their bytes.
              Without the region the search trades the samples' spectra for
              its own figure.

The reference follows the player's positions, so no figure here can see a
wrong pitch, a late note or a dropped note.

The tune is --tune NAME (default: $TUNE, else lost-patrol); its files are in
build/optimise/<tune>/ and data/<tune>/.  Both preparations are read
(song.py): fixed(), with volumes 0 to 64 and the pad's copy, and auto(), with
volumes in eighths of each sample's own and three stores.

  optimise.py log            compile with the read log: log.npz
  optimise.py run            anneal, then descend: cur.npy
  optimise.py score [FILE]   signal over error, dB (no FILE: bytes as computed)
  optimise.py ship           cur.npy -> data/<tune>/bytes.npy
"""
import argparse, json, os, sys, time
import numpy as np
from numba import njit
from scipy import signal

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, HERE)
import tunes
from tunes import TUNE, CFG
OUT = os.path.join(ROOT, "build", "optimise", TUNE)
LOG, CUR = os.path.join(OUT, "log.npz"), os.path.join(OUT, "cur.npy")
BYTES = os.path.join(os.environ.get("TUNEDATA") or os.path.join(ROOT, "data", TUNE), "bytes.npy")
RESPONSE = os.path.join(ROOT, "data", "response.json")
FS, T, NL = 62500.0, 4, 15
FM = FS / T                             # frames a second
R = 48                                  # the weighting filter is 2R + 1 taps at the frame rate
FLOOR = 0.01                            # the least weight a frequency has, as a share of the greatest
LP = 7000.0                             # the reference's low-pass, Hz
FIT = 5.0                               # the gain and offset are fitted on frames within this many levels of rest ...
GNOM = 15.75                            # ... taking this many levels to a unit of the reference
PFLOOR, PWIN = 0.01, 1.0                # the passage weighting's floor and window
DMAX, FROZEN = 2, CFG["frozen"]         # the trust region (FROZEN: the tune's samples kept as computed)
BLK, ETOL, DC = 16, 0.25, 1
ANNEAL = (150, 3.0, 1)                  # sweeps, starting temperature, seed
DESCEND = (12, 0.0, 2)
SPAN = 2                                # descent tries each byte this far either side
SPANS = (("whole tune", 0, 1e9), ("0-10 s", 0, 10), ("40-70 s", 40, 70))
STORES = {"bank": 0, "main": 1, "hi": 2}
FIXED = CFG["prep"] == "fixed"


# ------------------------------------------------------------------ the reference
def positions(cp):
    """(sample, position in the original sample, volume) of each channel in each frame, from the compiler's log.
    The fetch truncates, so over a note it reads mean(fraction) of a stored byte late: taken out here."""
    sg, nf = cp.sg, cp.nf
    plog, meta = cp.plog[:nf + 1], cp.meta[:nf + 1]
    vols = np.array(sg["vols"])
    smp, pos, vol = np.zeros((nf, 4), np.int8), np.zeros((nf, 4)), np.zeros((nf, 4), np.float32)
    for c in range(4):
        nt = meta[:nf, c, 0]
        for note in np.unique(nt):
            if note < 0:
                continue
            s = sg["notes"][note][0]
            sm = song.info(sg, note)
            idx = np.flatnonzero(nt == note)
            nxt = np.minimum(idx + 1, len(plog) - 1)
            adv = (plog[nxt, c] - plog[idx, c]) / 256.0 / sm["rho"]
            cont = (meta[nxt, c, 0] == note) & (adv >= 0) & (adv < 64)
            fr = (plog[idx, c] & 255) / 256.0
            seg = np.concatenate([[0], np.cumsum(~cont[:-1] | (np.diff(idx) != 1))])
            mfr = (np.bincount(seg, fr) / np.bincount(seg))[seg]
            pp = (plog[idx, c] / 256.0 - mfr - sm["addr"]) / sm["rho"] + 0.5
            if sg["oloop"][s]:
                ls, ll = sg["oloop"][s]
                pp = np.where(pp >= ls + ll, ls + np.mod(pp - ls, ll), pp)
            smp[idx, c], pos[idx, c], vol[idx, c] = s, pp, vols[meta[idx, c, 1]] * (1.0 if FIXED else sm["vol"] / 8.0)     # (auto(): volumes are eighths of the sample's own)
    return smp, pos, vol


def integral(d, cs, loop, p):
    """The integral from 0 to p of sample d held flat between its values (cs: its running sum): silence after a
    one-shot's end, a loop for ever."""
    L = len(d)

    def F(q):
        q = np.clip(q, 0, L)
        i = np.minimum(np.floor(q).astype(np.int64), L - 1)
        return cs[i] + (q - i) * d[i]
    if not loop:
        return F(p)
    ls, ll = loop
    le = ls + ll
    k, r = np.divmod(np.maximum(p - le, 0.0), ll)
    return np.where(p < le, F(p), F(np.full(1, float(le)))[0] + k * (cs[le] - cs[ls]) + F(ls + r) - cs[ls])


def tickref(smp, pos, vol, sg):
    """What Paula would be holding in every tick of every frame, the four channels summed, in units of full scale
    at volume 64.  The pointer moves linearly from a frame's position to the next frame's (it stays if the next
    frame is another note, steps back, or jumps 64 or more); tick k is the mean of the hold over the quarter of
    that move centred on k / 4, so tick 0 is centred on the frame's instant."""
    nf = len(smp)
    out = np.zeros(4 * nf)
    for c in range(4):
        s_c, p_c, v_c = smp[:, c].astype(np.int64), pos[:, c].astype(np.float64), vol[:, c].astype(np.float64)
        adv = np.zeros(nf)
        d_ = p_c[1:] - p_c[:-1]
        for s in np.unique(s_c[s_c > 0]):                       # (a loop's wrap is a step forward)
            lp = sg["oloop"][int(s)]
            if lp:
                m = (s_c[:-1] == s) & (d_ < 0)
                d_ = np.where(m & (d_ + lp[1] >= 0) & (d_ + lp[1] < 64), d_ + lp[1], d_)
        cont = (s_c[1:] == s_c[:-1]) & (d_ >= 0) & (d_ < 64)
        adv[:-1] = np.where(cont, d_, 0.0)
        for s in np.unique(s_c[s_c > 0]):
            idx = np.flatnonzero(s_c == s)
            d = np.asarray(sg["orig"][int(s)], np.float64)
            cs = np.concatenate([[0.0], np.cumsum(d)])
            lp = sg["oloop"][int(s)]
            for k in range(4):
                A = p_c[idx] + adv[idx] * (k - 0.5) / 4
                w = adv[idx] / 4
                if lp:
                    A = np.where(A >= lp[0] + lp[1], lp[0] + np.mod(A - lp[0], lp[1]), A)
                mv = w > 1e-9
                x = np.zeros(len(idx))
                x[mv] = (integral(d, cs, lp, (A + w)[mv]) - integral(d, cs, lp, np.maximum(A[mv], 0.0))) / w[mv]
                i0 = np.floor(A[~mv]).astype(np.int64)
                x[~mv] = d[np.clip(i0, 0, len(d) - 1)] * ((i0 >= 0) & (i0 < len(d)))
                out[4 * idx + k] += x * v_c[idx] / 64.0
    return out


def makelog():
    import lpt3, song
    globals()["song"] = song
    pl, sym, cp = lpt3.compile_song(computed=True, log=True)
    nf = cp.nf
    x = tickref(*positions(cp), cp.sg).astype(np.float32)
    opt = np.zeros(65536, bool)
    sof = np.zeros(65536, np.int8)                  # the stored copy each byte belongs to: 32 * its store + its sample
    for s, si in list(cp.info.items()) + list(cp.binfo.items()) + ([(7, cp.copy)] if FIXED else []):       # (7: the pad's copy)
        opt[si["base"]:si["base"] + si["n"]] = True
        sof[si["base"]:si["base"] + si["n"]] = s if FIXED else 32 * STORES[s[0]] + s[1]
    slip = np.zeros((3, NL), np.int8)
    for i, m in enumerate(pl.frames):
        for j in pl.frames[m].slip:
            slip[i + 1, j] = 1
    np.savez(LOG, alog=cp.alog[:nf], tlog=cp.tlog[:nf], heldf=cp.heldf[:nf], svcf=cp.svcf[:nf], fixf=cp.fixf[:nf], lev=cp.lev[:nf], x=x,
             M=cp.M, TAB=np.array(cp.tabdata), LT=np.array(cp.LT), opt=opt, sof=sof, slip=slip)
    print("%d frames, %d of them held; %d sample bytes to choose; levels 0 and 14 in %.2f%% and %.2f%% of frames" % (
        nf, int(cp.heldf[:nf].sum()), int(opt.sum()), 100 * (cp.lev[:nf] == 0).mean(), 100 * (cp.lev[:nf] == 14).mean()))


# ------------------------------------------------------------------ the weighting
def aweight_db(f):
    f = np.maximum(f, 1.0)
    ra = (12194.0 ** 2 * f ** 4) / ((f ** 2 + 20.6 ** 2) * np.sqrt((f ** 2 + 107.7 ** 2) * (f ** 2 + 737.9 ** 2)) * (f ** 2 + 12194.0 ** 2))
    return 20 * np.log10(ra) + 2.0


def response_db(f):
    """The Electron's response (data/response.json), interpolated in log frequency; below the table a second-order
    roll-off."""
    z = json.load(open(RESPONSE))
    f = np.maximum(np.asarray(f, float), 20.0)
    ff, vv = np.array(z["f"]), np.array(z["db"])
    return np.where(f < ff[0], vv[0] + 40 * np.log10(f / ff[0]), np.interp(np.log(f), np.log(ff), vv))


def wcurve(kind, f):
    if kind == "flat":
        return ((f >= 300) & (f <= 6000)).astype(float) + 0.03
    W = 10 ** ((response_db(f) + aweight_db(f)) / 10) * (f > 50)
    return W / W.max() + FLOOR


def weights(kind="weighted"):
    """The weighting as a filter at the frame rate: (the filter, its autocorrelation)."""
    f = np.linspace(0, FM / 2, 2049)
    h = np.fft.irfft(np.sqrt(wcurve(kind, f)))
    h = np.concatenate([h[-R:], h[:R + 1]]) * np.hanning(2 * R + 3)[1:-1]
    r = np.correlate(h, h, "full")
    return h / np.sqrt(r[2 * R]), (r / r[2 * R]).astype(np.float64)


# ------------------------------------------------------------------ the search's inner loops
@njit(cache=True)
def kof(n, A, TL, B, TAB):
    """Normal frame n's sum."""
    s = 0
    for v in range(4):
        b = B[A[n, v]]
        t = TL[n, v]
        s += b if t < 0 else TAB[t, b]
    return s


@njit(cache=True)
def lev1(k, sv, LT, slip):
    """(the level of the frame itself, the level of the held frames after it)"""
    L = LT[k]
    return L + slip[sv, L], L


@njit(cache=True)
def delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv, amp):
    """The change of the error if the frames lst[:m] (ascending, may repeat) are recomputed from the bytes as they
    now stand; df, dv: the frames whose level changes and by how much.  Returns (the change, their number)."""
    c = 0
    last = -1
    for i in range(m):
        n = lst[i]
        if n == last:
            continue
        last = n
        k2 = kof(n, A, TL, B, TAB)
        k1 = kc[n]
        if k2 == k1:
            continue
        a1, h1 = lev1(k1, svc[n], LT, slip)
        a2, h2 = lev1(k2, svc[n], LT, slip)
        if a2 != a1:
            df[c] = fs[n]; dv[c] = (a2 - a1) * amp[fs[n]]; c += 1
        if h2 != h1:
            for f in range(fs[n] + 1, fe[n]):
                df[c] = f; dv[c] = (h2 - h1) * amp[f]; c += 1
    dE = 0.0
    j0 = 0
    for i in range(c):
        dE += 2.0 * dv[i] * w[df[i]]
        while df[i] - df[j0] > RR:
            j0 += 1
        for j in range(j0, i):
            dE += 2.0 * dv[i] * dv[j] * r[RR + df[i] - df[j]]
        dE += dv[i] * dv[i] * r[RR]
    return dE, c


@njit(cache=True)
def commit(lst, m, c, A, TL, B, TAB, kc, e, w, r, RR, df, dv):
    last = -1
    for i in range(m):
        n = lst[i]
        if n != last:
            kc[n] = kof(n, A, TL, B, TAB)
            last = n
    nf = len(e)
    for i in range(c):
        f = df[i]
        e[f] += dv[i]
        lo = max(0, f - RR)
        hi = min(nf - 1, f + RR)
        for g in range(lo, hi + 1):
            w[g] += dv[i] * r[RR + g - f]


@njit(cache=True)
def _viol(x, lo, hi):
    return lo - x if x < lo else (x - hi if x > hi else 0.0)


@njit(cache=True)
def trust(a, v, B, blk, nxt, S1, EN, DF, Elo, Ehi, Dlo, Dhi, dc, apply):
    """Would byte a = v keep its block inside the trust region: |sum of the changes| <= dc, the energy
    sum (B - 16)^2 within [Elo, Ehi], the difference energy sum (B[i] - B[i-1])^2 within [Dlo, Dhi]?  apply: commit
    the change to the running sums.  nxt[a]: a + 1 is the same sample's next byte; a difference belongs to the
    later byte's block."""
    b1 = blk[a]
    if b1 < 0:
        return True
    old = B[a]
    dS = v - old
    dE = (v - 16) * (v - 16) - (old - 16) * (old - 16)
    dD1 = 0
    if a > 0 and nxt[a - 1] == 1:
        p = B[a - 1]
        dD1 = (v - p) * (v - p) - (old - p) * (old - p)
    b2 = -1
    dD2 = 0
    if nxt[a] == 1:
        q = B[a + 1]
        b2 = blk[a + 1]
        dD2 = (q - v) * (q - v) - (q - old) * (q - old)
    if b2 == b1:
        dD1 += dD2
        b2 = -1
    ok = True
    s0 = S1[b1]
    if _viol(float(s0 + dS), -dc, dc) > _viol(float(s0), -dc, dc):
        ok = False
    if _viol(float(EN[b1] + dE), Elo[b1], Ehi[b1]) > _viol(float(EN[b1]), Elo[b1], Ehi[b1]):
        ok = False
    if _viol(float(DF[b1] + dD1), Dlo[b1], Dhi[b1]) > _viol(float(DF[b1]), Dlo[b1], Dhi[b1]):
        ok = False
    if b2 >= 0 and _viol(float(DF[b2] + dD2), Dlo[b2], Dhi[b2]) > _viol(float(DF[b2]), Dlo[b2], Dhi[b2]):
        ok = False
    if apply:
        S1[b1] += dS; EN[b1] += dE; DF[b1] += dD1
        if b2 >= 0:
            DF[b2] += dD2
    return ok


@njit(cache=True)
def descend(order, ptr, rdn, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, e, w, r, RR, df, dv, amp, blo, bhi, blk, nxt, S1, EN, DF, Elo, Ehi, Dlo, Dhi, dc, span):
    """One pass of descent: each byte to the best of the values within span of it."""
    tot = 0.0
    nch = 0
    for a in order:
        m = ptr[a + 1] - ptr[a]
        if m == 0:
            continue
        lst = rdn[ptr[a]:ptr[a + 1]]
        cur = B[a]
        best, bv = -1e-9, cur
        for d in range(-span, span + 1):
            v = cur + d
            if d == 0 or v < blo[a] or v > bhi[a]:
                continue
            B[a] = cur
            if not trust(a, v, B, blk, nxt, S1, EN, DF, Elo, Ehi, Dlo, Dhi, dc, False):
                continue
            B[a] = v
            dE, c = delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv, amp)
            if dE < best:
                best, bv = dE, v
        B[a] = cur
        if bv != cur:
            trust(a, bv, B, blk, nxt, S1, EN, DF, Elo, Ehi, Dlo, Dhi, dc, True)
        B[a] = bv
        if bv != cur:
            dE, c = delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv, amp)
            commit(lst, m, c, A, TL, B, TAB, kc, e, w, r, RR, df, dv)
            tot += dE
            nch += 1
    return tot, nch


@njit(cache=True)
def anneal(order, ptr, rdn, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, e, w, r, RR, df, dv, amp, blo, bhi, blk, nxt, S1, EN, DF, Elo, Ehi, Dlo, Dhi, dc, temp, seed):
    """One pass of annealing: a random step of one for each byte, kept if it lowers the error or, with
    probability exp(-rise / temp), if it raises it."""
    np.random.seed(seed)
    tot = 0.0
    nch = 0
    for a in order:
        m = ptr[a + 1] - ptr[a]
        if m == 0:
            continue
        lst = rdn[ptr[a]:ptr[a + 1]]
        cur = B[a]
        v = cur + (1 if np.random.random() < 0.5 else -1)
        if v < blo[a] or v > bhi[a]:
            continue
        if not trust(a, v, B, blk, nxt, S1, EN, DF, Elo, Ehi, Dlo, Dhi, dc, False):
            continue
        B[a] = v
        dE, c = delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv, amp)
        if dE < 0.0 or (temp > 0.0 and np.random.random() < np.exp(-dE / temp)):
            B[a] = cur
            trust(a, v, B, blk, nxt, S1, EN, DF, Elo, Ehi, Dlo, Dhi, dc, True)
            B[a] = v
            commit(lst, m, c, A, TL, B, TAB, kc, e, w, r, RR, df, dv)
            tot += dE
            nch += 1
        else:
            B[a] = cur
    return tot, nch


# ------------------------------------------------------------------ the search
class State:
    """The log, the target and the error for a set of stored bytes (path: a file of them; None: as computed)."""

    def __init__(self, path=None):
        if not os.path.exists(LOG):
            sys.exit("no build/optimise/log.npz: run  optimise.py log  first")
        z = self.z = np.load(LOG)
        held = z["heldf"].astype(bool)
        nf = len(held)
        nrm = np.flatnonzero(~held)                 # the normal frames: each sets its own level and its held frames'
        self.nf, self.nrm = nf, nrm
        self.f0 = int(nrm[0])                       # (the frames before it hold the start level: left out)
        self.fs = nrm.astype(np.int64)
        brk = np.flatnonzero(~held | z["fixf"].astype(bool))        # (a JV record's level is its own: the run ends there)
        self.fe = np.concatenate([brk, [nf]])[np.searchsorted(brk, nrm, "right")].astype(np.int64)
        self.own = ~z["fixf"].astype(bool)
        self.own[:self.f0] = False
        self.A = np.ascontiguousarray(z["alog"][nrm]).astype(np.int32)
        self.TL = np.ascontiguousarray(z["tlog"][nrm]).astype(np.int8)
        self.svc = z["svcf"][nrm].astype(np.int8)
        self.slip = z["slip"].astype(np.int64)
        self.opt = z["opt"]
        self.B0 = (z["M"] >> 1).astype(np.int64)    # the bytes as computed, in 5-bit steps
        M = np.load(path) if path else z["M"]
        assert (M[~self.opt] == z["M"][~self.opt]).all(), "the file is not for this layout of the samples"
        self.B = (M >> 1).astype(np.int64)
        self.TAB = (z["TAB"][:, 0::2] >> 1).astype(np.int64)
        self.LT = z["LT"].astype(np.int64)
        self.h, self.r = weights()
        self.RR = 2 * R
        # ---- the target: the tick reference low-passed, at the frames' instants, fitted to the level scale
        xf = signal.fftconvolve(z["x"].astype(np.float64), signal.firwin(255, LP, fs=FS), "same")
        base = z["lev"].astype(np.float64)
        cc = [np.corrcoef(base[self.f0 + 8:nf - 8], -xf[4 * (self.f0 + 8) + d:4 * (nf - 8) + d:4])[0, 1] for d in range(-6, 7)]
        self.dtick = int(np.argmax(cc)) - 6         # the tick of the frame at which the model matches best
        v = np.zeros(nf)
        i = 4 * np.arange(nf) + self.dtick
        ok = (i >= 0) & (i < len(xf))
        v[ok] = xf[i[ok]]
        sel = np.zeros(nf, bool)
        sel[self.f0:] = np.abs(GNOM * v[self.f0:]) <= FIT
        g, o = np.polyfit(v[sel], base[sel], 1)
        self.gain, self.off = float(g), float(o)
        self.tgt = o + g * v
        # ---- the passage weighting
        sw = np.convolve(self.tgt - o, self.h, "same")
        win = np.hanning(int(PWIN * FM) | 1)
        P = signal.fftconvolve(sw ** 2, win / win.sum(), "same")
        P[:self.f0] = P[self.f0]
        self.amp = np.sqrt(P[self.f0:].mean() / np.maximum(P, PFLOOR * P[self.f0:].mean()))
        self.amp[:self.f0] = 0.0
        assert path or (self.levels() == z["lev"]).all(), "the optimiser's model of the player differs from the compiler's"
        self.reset_error()
        flat = self.A.reshape(-1)
        self.rdn = (np.argsort(flat, kind="stable") // 4).astype(np.int64)     # the frames that read each address
        cnt = np.bincount(flat, minlength=65536)
        self.ptr = np.concatenate([[0], np.cumsum(cnt)])
        self.addrs = np.flatnonzero(self.opt & (cnt > 0)).astype(np.int64)
        self.df = np.zeros(nf + 8, np.int64)
        self.dv = np.zeros(nf + 8, np.float64)
        self.region()

    def region(self):
        """The trust region about the computed bytes."""
        D = np.full(65536, DMAX, np.int64)
        for s in FROZEN:
            D[self.z["sof"] % 32 == s] = 0
        self.blo, self.bhi = np.maximum(self.B0 - D, 0), np.minimum(self.B0 + D, 31)
        assert ((self.B >= self.blo) & (self.B <= self.bhi)).all(), "the file's bytes are outside the trust region"
        sof = self.z["sof"].astype(np.int64)
        a = np.flatnonzero(self.opt)
        start = np.r_[True, (np.diff(a) != 1) | (sof[a][1:] != sof[a][:-1])]
        run = np.cumsum(start) - 1
        _, bid = np.unique(run * 100000 + (a - a[start][run]) // BLK, return_inverse=True)
        self.blk = np.full(65536, -1, np.int64)
        self.blk[a] = bid
        self.nxt = np.zeros(65536, np.int8)
        self.nxt[a[:-1]] = ~start[1:]
        nb = int(bid.max()) + 1

        def stats(B):
            d = np.where(start, 0.0, (B[a] - B[np.maximum(a - 1, 0)]) ** 2.0)
            return [np.bincount(bid, x, nb).astype(np.int64) for x in ((B - self.B0)[a], (B[a] - 16.0) ** 2, d)]
        _, E0, D0 = stats(self.B0)
        k = 10 ** (ETOL / 10.0)
        self.Elo, self.Ehi, self.Dlo, self.Dhi = E0 / 1.0, E0 * k, D0 / 1.0, D0 * k
        self.S1, self.EN, self.DF = stats(self.B)
        self.nblk = nb

    def levels(self):
        """Every frame's level, as the player would play these bytes."""
        k = np.zeros(len(self.nrm), np.int64)
        for v in range(4):
            b = self.B[self.A[:, v]]
            t = self.TL[:, v]
            k += np.where(t < 0, b, self.TAB[np.maximum(t, 0), b])
        self.kc = k
        L = self.LT[k]
        lev = self.z["lev"].astype(np.int64)
        lev[self.own] = np.repeat(L, self.fe - self.fs)
        lev[self.fs] = L + self.slip[self.svc, L]
        return lev

    def reset_error(self):
        self.e = ((self.levels() - self.tgt) * self.amp).astype(np.float64)
        self.w = np.convolve(self.e, self.r, "same")
        return float(self.e @ self.w)

    def save(self, path):
        M = self.z["M"].copy()
        M[self.opt] = (2 * self.B[self.opt]).astype(np.uint8)
        np.save(path, M)

    def score(self):
        """Signal (the target about its offset) over error, dB, as plain power ratios."""
        e = self.levels().astype(np.float64) - self.tgt
        s = self.tgt - self.off
        e[:self.f0] = 0
        s[:self.f0] = 0
        d = (self.B - self.B0)[self.opt]
        print("objective %.4f; bytes moved %.1f%%, largest move %d" % (self.reset_error() / (self.nf - self.f0), 100 * (d != 0).mean(), np.abs(d).max()))
        print("   %-9s %s" % ("", "  ".join("%10s" % n for n, _, _ in SPANS)))
        for kind in ("weighted", "flat"):
            h, _ = weights(kind)
            ew, sw = np.convolve(e, h, "same"), np.convolve(s, h, "same")
            print("   %-9s %s" % (kind, "  ".join("%10.2f" % (10 * np.log10((sw[int(a * FM):int(b * FM)] ** 2).sum() / (ew[int(a * FM):int(b * FM)] ** 2).sum())) for _, a, b in SPANS)))

    def search(self, sweeps, temp, seed):
        """sweeps passes over the bytes in random order: annealing while the temperature (falling linearly to
        nothing four sweeps before the end) is above zero, then descent until a pass changes nothing."""
        E0 = self.reset_error()
        self.score()
        rng = np.random.default_rng(seed)
        t0 = time.time()
        for it in range(sweeps):
            order = rng.permutation(self.addrs)
            tmp = temp * (1.0 - it / max(1, sweeps - 4)) if temp else 0.0
            args = (order, self.ptr, self.rdn, self.A, self.TL, self.B, self.TAB, self.LT, self.slip, self.svc, self.fs, self.fe, self.kc, self.e, self.w,
                    self.r, self.RR, self.df, self.dv, self.amp, self.blo, self.bhi, self.blk, self.nxt, self.S1, self.EN, self.DF, self.Elo, self.Ehi,
                    self.Dlo, self.Dhi, float(DC))
            dE, n = anneal(*args, tmp, int(rng.integers(1 << 30))) if tmp > 0 else descend(*args, SPAN)
            if it % 10 == 9 or it == sweeps - 1 or not temp:
                E = float(self.e @ self.w)
                print("sweep %d (temperature %.2f): %d bytes, %+.0f; error %.1f%%; %.0f s" % (it, tmp, n, dE, 100 * E / E0, time.time() - t0), flush=True)
            if tmp == 0 and n == 0:
                break
        self.save(CUR)


def run():
    st = State()
    print("target: tick %d of the frame; %.3f levels to a unit, offset %.3f; %d blocks of %d bytes" % (st.dtick, -st.gain, st.off, st.nblk, BLK))
    st.search(*ANNEAL)
    st = State(CUR)                                 # (the error afresh: the running sums have drifted)
    st.search(*DESCEND)
    st.score()
    print("wrote %s" % os.path.relpath(CUR, ROOT))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Chooses the stored sample bytes against an Amiga 500 reference (see the top of this file).")
    tunes.argument(ap)
    ap.add_argument("cmd", choices=["log", "run", "score", "ship"], help="log: compile with the read log; run: search from the bytes as computed; "
                    "score: signal over error; ship: copy the result to data/<tune>/bytes.npy")
    ap.add_argument("file", nargs="?", help="score: the file of bytes (default: as computed)")
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    if a.cmd == "log":
        makelog()
    elif a.cmd == "run":
        run()
    elif a.cmd == "ship":
        import shutil
        shutil.copyfile(CUR, BYTES)
        print("wrote %s" % os.path.relpath(BYTES, ROOT))
    else:
        State(a.file).score()

#!/usr/bin/env python3
"""The optimiser: the tune's stored bytes chosen for the player that will
read them.

The compiler (lpt2.py) knows which byte every voice reads in every frame,
which table it goes through and what level the sum then picks.  None of that
depends on the bytes' values, so the values are free: this chooses every
sample byte, every volume-table entry and the level table to minimise the
error of the levels played against the reference (lpref.py: a band-limited
rendering of the same notes at the same positions), weighted by the measured
speaker and the ear, by simulated annealing and coordinate descent on the
exact model of the player.

  lpopt.py log                 compile with the read log and make the reference: build/lpopt/log.npz
  lpopt.py run [--sweeps N]    optimise from build/lpopt/cur.npz if it is there, else from the computed values;
                               writes cur.npz as it goes
      --temp T                 simulated annealing from temperature T down to 0 over the sweeps (0: descent only)
      --tabs K, --lt K         the volume tables (the level table) every K sweeps
  lpopt.py score [FILE]        the score of FILE's levels over several stretches (no FILE: the computed values at
                               the shipped gain)
  lpopt.py ship [FILE]         FILE (default cur.npz) stripped to what the build needs: data/lpt3-opt.npz

The README gives the whole procedure.  lpt3.py builds from data/lpt3-opt.npz;
lpt3.py --opt build/lpopt/cur.npz builds from a result not yet shipped.

The bytes chosen are those of the samples and of the pad's pre-scaled copy.
The pad's second copy (the one with the fade-in in its bytes) is not among
them: it keeps the values the compiler computes.

What this cannot do: the gain it finds is a reshaping of the error towards
frequencies the weighting counts for less, so it is only as good as the
speaker's measured response.
"""
import argparse, os, sys, time
import numpy as np
from numba import njit

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
OUT = os.path.join(ROOT, "build", "lpopt")
FS, T, NL = 62500.0, 4, 15
R = 20                                  # the weighting filter is 2R + 1 taps at the frame rate
FLOOR = 0.01                            # the least weight any frequency has, as a fraction of the greatest
SPAN = 2                                # descent tries each byte this far either side of its value
CUR = os.path.join(OUT, "cur.npz")


def ship(path):
    z = np.load(path)
    np.savez_compressed(os.path.join(ROOT, "data", "lpt3-opt.npz"), M=z["M"], TAB=z["TAB"], LT=z["LT"][:125])
    print("wrote data/lpt3-opt.npz")


def makelog():
    import lpt3, lpref
    pl, sym, cp = lpt3.compile_song(log=True)       # (the values the compiler computes, at the shipped gain)
    nf = cp.nf
    x = lpref.reference(cp, 0, nf).astype(np.float32)
    opt = np.zeros(65536, bool)
    for si in list(cp.info.values()) + list(cp.binfo.values()) + [cp.copy]:
        opt[si["base"]:si["base"] + si["n"]] = True
    slip = np.zeros((3, NL), np.int8)
    for i, m in enumerate("AB"):
        for j in pl.frames[m].slip:
            slip[i + 1, j] = 1
    np.savez(os.path.join(OUT, "log.npz"), alog=cp.alog[:nf], tlog=cp.tlog[:nf], heldf=cp.heldf[:nf], svcf=cp.svcf[:nf],
             lev=cp.lev[:nf], x=x, M=cp.M, TAB=np.array(cp.tabdata), LT=np.array(cp.LT), opt=opt, slip=slip)
    print("log: %d frames, %d of them held; %d sample bytes to choose; %d tables" % (nf, int(cp.heldf[:nf].sum()), int(opt.sum()), len(cp.tabdata)))


def weights():
    """The score's weighting as a filter at the frame rate: (h's autocorrelation r, half length)."""
    import weight
    FM = FS / T
    n = 1024
    f = np.linspace(0, FM / 2, n + 1)
    W = weight.weight2(f) * (f > 50)
    W = W / W.max() + FLOOR
    h = np.fft.irfft(np.sqrt(W))
    h = np.concatenate([h[-R:], h[:R + 1]]) * np.hanning(2 * R + 3)[1:-1]
    r = np.correlate(h, h, "full")
    return (r / r[2 * R]).astype(np.float64)


@njit(cache=True)
def kof(n, A, TL, B, TAB):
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
def delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv):
    """The change of the objective if the frames lst[:m] (ascending, may repeat) are recomputed from the parameters
    as they now stand; df, dv: the output frames whose level changes and by how much.  Returns (dE, count)."""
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
            df[c] = fs[n]; dv[c] = a2 - a1; c += 1
        if h2 != h1:
            for f in range(fs[n] + 1, fe[n]):
                df[c] = f; dv[c] = h2 - h1; c += 1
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
def sweep_bytes(order, ptr, rdn, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, e, w, r, RR, df, dv, span):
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
            if d == 0 or v < 0 or v > 31:
                continue
            B[a] = v
            dE, c = delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv)
            if dE < best:
                best, bv = dE, v
        B[a] = bv
        if bv != cur:
            dE, c = delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv)
            commit(lst, m, c, A, TL, B, TAB, kc, e, w, r, RR, df, dv)
            tot += dE
            nch += 1
    return tot, nch


@njit(cache=True)
def sweep_tabs(A, TL, B, TAB, LT, slip, svc, fs, fe, kc, e, w, r, RR, df, dv, lst):
    tot = 0.0
    nch = 0
    nn = A.shape[0]
    for t in range(TAB.shape[0]):
        for b in range(32):
            m = 0
            for n in range(nn):
                for v in range(4):
                    if TL[n, v] == t and B[A[n, v]] == b:
                        lst[m] = n; m += 1
                        break
            if m == 0:
                continue
            cur = TAB[t, b]
            best, bv = -1e-9, cur
            for d in (-2, -1, 1, 2):
                v2 = cur + d
                if v2 < 0 or v2 > 31:
                    continue
                TAB[t, b] = v2
                dE, c = delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv)
                if dE < best:
                    best, bv = dE, v2
            TAB[t, b] = bv
            if bv != cur:
                dE, c = delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv)
                commit(lst, m, c, A, TL, B, TAB, kc, e, w, r, RR, df, dv)
                tot += dE
                nch += 1
    return tot, nch


@njit(cache=True)
def anneal_bytes(order, ptr, rdn, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, e, w, r, RR, df, dv, temp, seed):
    """One pass of simulated annealing: a random step of one for each byte, kept if it lowers the error or, with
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
        if v < 0 or v > 31:
            continue
        B[a] = v
        dE, c = delta(lst, m, A, TL, B, TAB, LT, slip, svc, fs, fe, kc, w, r, RR, df, dv)
        if dE < 0.0 or (temp > 0.0 and np.random.random() < np.exp(-dE / temp)):
            commit(lst, m, c, A, TL, B, TAB, kc, e, w, r, RR, df, dv)
            tot += dE
            nch += 1
        else:
            B[a] = cur
    return tot, nch


@njit(cache=True)
def sweep_lt(LT, slip, svc, fs, fe, kc, e, w, r, RR, df, dv, lst):
    """The level table's entries, each a step up or down if that lowers the error (kept monotonic)."""
    tot = 0.0
    nch = 0
    nn = len(kc)
    for kv in range(125):
        m = 0
        for n in range(nn):
            if kc[n] == kv:
                lst[m] = n; m += 1
        if m == 0:
            continue
        cur = LT[kv]
        best, bv, bc = -1e-9, cur, 0
        for d in (-1, 1):
            v2 = cur + d
            if v2 < 0 or v2 > 14 or (kv > 0 and v2 > LT[kv - 1]) or (kv < 124 and v2 < LT[kv + 1]):
                continue
            c = 0
            for i in range(m):
                n = lst[i]
                a1 = cur + slip[svc[n], cur]
                a2 = v2 + slip[svc[n], v2]
                if a2 != a1:
                    df[c] = fs[n]; dv[c] = a2 - a1; c += 1
                for f in range(fs[n] + 1, fe[n]):
                    df[c] = f; dv[c] = v2 - cur; c += 1
            dE = 0.0
            j0 = 0
            for i in range(c):
                dE += 2.0 * dv[i] * w[df[i]]
                while df[i] - df[j0] > RR:
                    j0 += 1
                for j in range(j0, i):
                    dE += 2.0 * dv[i] * dv[j] * r[RR + df[i] - df[j]]
                dE += dv[i] * dv[i] * r[RR]
            if dE < best:
                best, bv = dE, v2
        if bv != cur:
            c = 0
            for i in range(m):
                n = lst[i]
                a1 = cur + slip[svc[n], cur]
                a2 = bv + slip[svc[n], bv]
                if a2 != a1:
                    df[c] = fs[n]; dv[c] = a2 - a1; c += 1
                for f in range(fs[n] + 1, fe[n]):
                    df[c] = f; dv[c] = bv - cur; c += 1
            LT[kv] = bv
            nf = len(e)
            for i in range(c):
                f = df[i]
                e[f] += dv[i]
                for g in range(max(0, f - RR), min(nf - 1, f + RR) + 1):
                    w[g] += dv[i] * r[RR + g - f]
            tot += best
            nch += 1
    return tot, nch


class State:
    def __init__(self, cur=None):
        if not os.path.exists(os.path.join(OUT, "log.npz")):
            sys.exit("no build/lpopt/log.npz: run  lpopt.py log  first")
        z = np.load(os.path.join(OUT, "log.npz"))
        self.z = z
        held = z["heldf"].astype(bool)
        nf = len(held)
        nrm = np.flatnonzero(~held)
        assert not held[nrm[0]:].all()
        self.nf, self.nrm = nf, nrm
        self.f0 = int(nrm[0])                       # (the frames before the first normal one hold the start level: left out)
        self.fs = nrm.astype(np.int64)
        self.fe = np.concatenate([nrm[1:], [nf]]).astype(np.int64)
        self.A = np.ascontiguousarray(z["alog"][nrm]).astype(np.int32)
        self.TL = np.ascontiguousarray(z["tlog"][nrm]).astype(np.int8)
        self.svc = z["svcf"][nrm].astype(np.int8)
        self.slip = z["slip"].astype(np.int64)
        src = cur if cur is not None else z
        assert (src["M"][~z["opt"]] == z["M"][~z["opt"]]).all(), "the file is not for this layout of the samples"
        self.B = (src["M"] >> 1).astype(np.int64)
        self.TAB = (np.array(src["TAB"])[:, 0::2] >> 1).astype(np.int64)
        self.LT = np.concatenate([src["LT"].astype(np.int64), np.full(128, src["LT"][-1], np.int64)])[:128]
        self.opt = z["opt"]
        self.x = z["x"]
        self.r = weights()
        self.RR = 2 * R
        # the target level of each frame: the reference at the tick that the levels follow best
        lev = self.levels()
        assert cur is not None or (lev == z["lev"]).all(), "the optimiser's model of the player differs from the compiler's"
        best = None
        for d in range(T):
            t = 7.0 - (self.x[d::T][:nf].astype(np.float64) - 0.5) / 0.47 * 7.0
            c = np.corrcoef(z["lev"][self.f0:], t[self.f0:])[0, 1]
            if best is None or c > best[0]:
                best = (c, d, t)
        self.tgt = best[2]
        self.reset_error()
        # the reads of each byte
        flat = self.A.reshape(-1)
        ordr = np.argsort(flat, kind="stable")
        self.rdn = (ordr // 4).astype(np.int64)
        cnt = np.bincount(flat, minlength=65536)
        self.ptr = np.concatenate([[0], np.cumsum(cnt)])
        self.addrs = np.flatnonzero(self.opt & (cnt > 0)).astype(np.int64)
        self.df = np.zeros(nf + 8, np.int64)
        self.dv = np.zeros(nf + 8, np.float64)

    def levels(self):
        """Every frame's level from the parameters (as the player would play them)."""
        k = np.zeros(len(self.nrm), np.int64)
        for v in range(4):
            b = self.B[self.A[:, v]]
            t = self.TL[:, v]
            k += np.where(t < 0, b, self.TAB[np.maximum(t, 0), b])
        self.kc = k
        L = self.LT[k]
        lev = np.zeros(self.nf, np.int64)
        lev[:self.f0] = self.z["lev"][:self.f0]
        rep = self.fe - self.fs
        lev[self.f0:] = np.repeat(L, rep)
        lev[self.fs] = L + self.slip[self.svc, L]
        return lev

    def reset_error(self):
        lev = self.levels()
        e = lev - self.tgt
        e[:self.f0] = 0
        self.e = e.astype(np.float64)
        self.w = np.convolve(self.e, self.r, "same")
        return float(self.e @ self.w)

    def save(self):
        M = self.z["M"].copy()
        M[self.opt] = (2 * self.B[self.opt]).astype(np.uint8)
        TAB = np.zeros((self.TAB.shape[0], 64), np.uint8)
        TAB[:, 0::2] = 2 * self.TAB
        np.savez(CUR, M=M, TAB=TAB, LT=self.LT[:125])

    def score(self, windows=((40, 30), (5, 20), (100, 30), (0, 170))):
        import lpref
        y = lpref.ticks(self.levels()).astype(np.float32)
        out = []
        for a, n in windows:
            i0, i1 = int(a * FS), int((a + n) * FS)
            out.append("%g-%g s: %s" % (a, a + n, lpref.score(y[i0:i1].astype(float), self.x[i0:i1].astype(float))))
        return out


def run(sweeps, tabs_every, temp=0.0, lt=0):
    st = State(np.load(CUR) if os.path.exists(CUR) else None)
    E0 = st.reset_error()
    print("frames %d; weighted error %.0f; %s" % (st.nf, E0, st.score(((40, 30), (0, 170)))), flush=True)
    rng = np.random.default_rng(int(time.time()))
    lst = np.zeros(len(st.nrm) + 8, np.int64)
    args = lambda: (st.A, st.TL, st.B, st.TAB, st.LT, st.slip, st.svc, st.fs, st.fe, st.kc, st.e, st.w, st.r, st.RR, st.df, st.dv)
    t0 = time.time()
    for it in range(sweeps):
        order = rng.permutation(st.addrs)
        tmp = temp * (1.0 - it / max(1, sweeps - 4)) if temp else 0.0
        if tmp > 0:
            dE, n = anneal_bytes(order, st.ptr, st.rdn, *args(), tmp, int(rng.integers(1 << 30)))
        else:
            dE, n = sweep_bytes(order, st.ptr, st.rdn, *args(), SPAN)
        msg = "sweep %d (temp %.1f): %d bytes, %+.0f" % (it, tmp, n, dE)
        if tabs_every and it % tabs_every == tabs_every - 1:
            dT, nt = sweep_tabs(*args(), lst)
            msg += "; %d table entries, %+.0f" % (nt, dT)
        if lt and it % lt == lt - 1:
            dL, nl = sweep_lt(st.LT, st.slip, st.svc, st.fs, st.fe, st.kc, st.e, st.w, st.r, st.RR, st.df, st.dv, lst)
            msg += "; %d level-table entries, %+.0f" % (nl, dL)
        E = float(st.e @ st.w)
        if it % 10 == 9 or it == sweeps - 1 or sweeps <= 12:
            print("%s; error %.0f; %.0f s" % (msg, E, time.time() - t0), flush=True)
            st.save()
        if tmp == 0 and n == 0:
            break
    Ex = st.reset_error()
    st.save()
    print("error %.0f (%.1f%% of this run's start)" % (Ex, 100 * Ex / E0))
    for s in st.score():
        print("   " + s, flush=True)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["log", "run", "score", "ship"])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--sweeps", type=int, default=12)
    ap.add_argument("--temp", type=float, default=0.0)
    ap.add_argument("--tabs", type=int, default=3)
    ap.add_argument("--lt", type=int, default=0)
    a = ap.parse_args()
    if a.cmd == "log":
        makelog()
    elif a.cmd == "run":
        run(a.sweeps, a.tabs, a.temp, a.lt)
    elif a.cmd == "ship":
        ship(a.file or CUR)
    else:
        st = State(np.load(a.file) if a.file else None)
        for s in st.score():
            print(s)

"""The song: the MOD's samples prepared for the player, and its events.

song() prepares the tune as its configuration says (tunes.py: prep).

  fixed()   Lost Patrol.  The stored rates, the loop's length and the
            lengths kept are given in tunes.py.  Each sample is high-passed,
            scaled and resampled: a drum to one stored byte a frame, a tonal
            sample to its given rate, a loop to its given length.  One
            store.  The events come a row of the tune at a time
            (modfile.rows): notes, changes of volume and cuts, at volumes 0
            to 64.
  auto()    Woodland.  Each sample is stored at the rate at which its
            highest note steps TOP 256ths of a stored byte a frame, and no
            faster than the MOD has it.  A one-shot's tail is cut where its
            scaled bytes fall to silence; a short loop is stored as several
            turns.  Three stores: "bank" (the copies for the channel that
            the mixer-bank voice plays, the least used at lower rates until
            all fit), "main" (the other channels' copies) and "hi" (second
            copies at up to twice the rate, in main RAM's spare bytes, for
            the notes low enough to step through them).  The events come a
            tick at a time (modfile.ticks): notes, changes of volume and
            changes of pitch, at volumes in eighths of the sample's own.
            The bank's channel has no volume table, so its notes play at
            their samples' own volumes; a slide's volumes are sent on every
            VOLEVERYth tick; the notes named in the configuration's drop are
            not played.  dropped counts what the events lost.

info(), exact() and step16() read a note's stored sample and step from
either.
"""
import os
from fractions import Fraction
import numpy as np
from scipy import signal

import modfile
from modfile import parse, PAULA
from tunes import TUNE, CFG

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
MOD = os.path.join(ROOT, CFG["mod"])
FS = 62500.0                 # the ULA's ticks a second
FM = FS / 4                  # the mix rate: a frame is four ticks
GAIN = CFG["gain"]           # the stored bytes' gain (common.scale)
BASE = 0x0400                # fixed(): where the samples are numbered from ("addr" below; the compiler places them)
# ---- auto():
TOP = 246                    # the step (256ths of a stored byte a frame) of a sample's highest note: room for the pitch correction
MINSHRINK = 0.25             # the least a bank sample's rate is cut to make the bank's samples fit
TAILRMS, TAILWIN, TAILFADE = 1.0, 32, 16        # a one-shot ends where a window's rms of its scaled bytes falls under this (5-bit steps); the fade
MINLOOP = 2048               # a shorter loop is stored as many turns as make this (original samples): fewer wraps
HP = 300.0                   # the high-pass, Hz at a sample's median pitch
VOLEVERY = 2                 # a slide's volume changes are sent on every VOLEVERYth tick only (a cut at once): fewer records
QMAX = 18                    # the loudest volume played, eighths of the sample's own


def resample(x, rho):
    fr = Fraction(rho).limit_denominator(4000)
    return signal.resample_poly(x, fr.numerator, fr.denominator, window=("kaiser", 9.0)), float(fr)


def fixed():
    """Samples at the rates and lengths the tune's configuration gives.  Returns a dict: mem (the stored samples,
    7 bits), smp (for each sample: addr, n, loop, ratio, orig: the high-passed sample at the MOD's rate and, for a
    loop, oloop: the loop in the original), notes [(sample, period, volume)], rows (in play order: a list of
    (channel, note index, volume) each; note None is a change of volume, -1 a cut), vols (the volumes used)."""
    RHO, LOOPLEN, TAIL, VOLMERGE, HP, HP_OF = (CFG[k] for k in ("rho", "looplen", "tail", "volmerge", "hp", "hp_of"))
    samples, order, pats = parse(MOD)
    rows, speed = modfile.rows(samples, order, pats)
    periods = {}
    for r in rows:
        for c, s, p, v, vo in r:
            if not vo:
                periods.setdefault(s, set()).add(p)
    # how far into each sample any note gets (original samples)
    need, cur = {}, [None] * 4

    def close(c, t):
        if cur[c]:
            s, p, t0 = cur[c]
            need[s] = max(need.get(s, 0), (t - t0) * PAULA / p)
    for ri, r in enumerate(rows):
        for c, s, p, v, vo in r:
            if not vo:
                close(c, ri * speed * 0.02)
                cur[c] = (s, p, ri * speed * 0.02)
            elif v == 0:
                close(c, ri * speed * 0.02)
                cur[c] = None
    for c in range(4):
        close(c, len(rows) * speed * 0.02)
    maxstep = {s: PAULA / min(ps) / FM for s, ps in periods.items()}
    # the low frequencies taken out of each sample, then all scaled up to the range
    data = {}
    for s in sorted(samples):
        d = samples[s]["data"].astype(float) / 128.0
        loop = samples[s]["loop"]
        if s in periods:
            sos = signal.butter(2, HP_OF.get(s, HP), "high", fs=PAULA / float(np.median(sorted(periods[s]))), output="sos")
            if loop:
                ls, ll = loop
                f = signal.sosfiltfilt(sos, np.concatenate([d[:ls]] + [d[ls:ls + ll]] * 6))
                d = np.concatenate([f[:ls], f[ls + 2 * ll:ls + 3 * ll]])       # (a turn from the middle: it joins itself)
            else:
                d = signal.sosfiltfilt(sos, d)
        data[s] = d
    k = 0.98 / max(np.abs(d).max() for d in data.values())
    data = {s: d * k for s, d in data.items()}
    mem = bytearray()
    smp = {}
    for s in sorted(samples):
        d = data[s]
        loop = samples[s]["loop"]
        if loop:
            ls, ll = loop
            LL = LOOPLEN[s]
            rho = LL / ll
            y, rho2 = resample(np.concatenate([d[:ls]] + [d[ls:ls + ll]] * 4), rho)
            assert abs(rho2 - rho) < 1e-9, (rho, rho2)
            ls2 = int(round(ls * rho))
            y = y[:ls2 + LL + int(TAIL * maxstep[s] * rho) + 8]
            info = {"loop": (ls2, LL), "oloop": (ls, ll)}
        else:
            if s in RHO:
                rho = RHO[s]
            else:
                assert len(periods[s]) == 1, (s, periods[s])
                rho = FM * list(periods[s])[0] / PAULA          # a drum: one stored sample a frame
            y, rho = resample(d, rho)
            y = y[:int(min(len(d), need[s] + 8) * rho) + 1]
            info = {"loop": None}
        q = np.clip(np.round(64 + 63.5 * y), 1, 127).astype(np.uint8)
        info.update(addr=BASE + len(mem), n=len(q), ratio=rho, orig=d)
        mem += q.tobytes()
        smp[s] = info
    vm = lambda v: VOLMERGE.get(v, v)
    notes, vols = [], set()
    ev = []
    nxt_is_note = {}                # (row, channel) of a volume-only event -> the channel's next event is a note
    last = [None] * 4
    for ri, r in enumerate(rows):
        for c, s, p, v, vo in r:
            if last[c] is not None:
                nxt_is_note[last[c]] = not vo
            last[c] = (ri, c) if vo else None
    for ri, r in enumerate(rows):
        e = []
        for c, s, p, v, vo in r:
            v = vm(v)
            if vo and v == 0 and nxt_is_note.get((ri, c), True):
                e.append((c, -1, 0))                # a cut: the note is over
                continue
            vols.add(v)
            if vo:
                e.append((c, None, v))
            else:
                k = (s, p, v)
                if k not in notes:
                    notes.append(k)
                e.append((c, notes.index(k), v))
        ev.append(e)
    for i in smp.values():
        i["rho"] = i["ratio"]
    return {"mem": bytes(mem), "smp": smp, "notes": notes, "rows": ev, "vols": sorted(vols | {64}),
            "orig": {s: i["orig"] for s, i in smp.items()}, "oloop": {s: i.get("oloop") for s, i in smp.items()}}


def quant(v, nat):
    """A volume as eighths of the sample's own: whole eighths up to 8, quarters above."""
    r = 8.0 * v / nat
    if v == 0:
        return 0
    return min(QMAX, max(1, int(round(r))) if r <= 8.5 else 2 * int(round(r / 2)))


def auto(npos=None):
    """Samples at rates set by their highest notes, their tails trimmed, in three stores.  Returns a dict: smp
    ({store: {sample: q (the stored sample, 7 bits), n, loop (start, length, stored bytes) or None, ratio (stored
    bytes per original sample, times the finetune), vol (its own volume), addr (a number for the logs)}}), notes
    [(sample, period, volume, store)], rows (one for each TICK: a list of (channel, note index, volume); note None
    is a change of volume; (channel, "P", period) a change of pitch), vols (the volumes used, eighths), tick
    (seconds), starts (the tick each position starts at), dropped (a census of what the events lost), gc (the
    bytes cut from each one-shot's tail), use ((notes, ticks) played from each copy)."""
    BANKCH, BANKPRI, HICOPY, DROP, BANKCAP, MAINCAP = (CFG[k] for k in ("bankch", "bankpri", "hicopy", "drop", "bankcap", "maincap"))
    samples, order, pats = parse(MOD)
    ticks, speed, starts = modfile.ticks(samples, order, pats, npos)
    ftf = {s: 2.0 ** (samples[s]["ft"] / 96.0) for s in samples}       # finetune: eighths of a semitone
    # ---- loops: a short one stored as several turns
    for s, sm in samples.items():
        if sm["loop"] and sm["loop"][1] < MINLOOP:
            ls, ll = sm["loop"]
            k = -(-MINLOOP // ll)
            sm["data"] = np.concatenate([sm["data"][:ls]] + [sm["data"][ls:ls + ll]] * k)
            sm["loop"] = (ls, ll * k)
    # ---- the census: every note's life (its highest pitch, how far into the sample it gets, original samples)
    recs, cur = {}, [None] * 4
    for ti, t in enumerate(ticks + [[("end", c) for c in range(4)]]):
        for e in t:
            c = e[1]
            if e[0] in ("note", "end") or (e[0] == "vol" and e[2] == 0):
                cur[c] = None
            if e[0] == "note" and (c, e[2]) not in DROP:
                cur[c] = recs[(ti, c)] = dict(s=e[2], c=c, p=e[3], pmin=e[3], pos=0.0, ticks=0)
            elif e[0] == "per" and cur[c]:
                cur[c]["p"] = e[2]
                cur[c]["pmin"] = min(cur[c]["pmin"], e[2])
        for c in range(4):
            if cur[c]:
                cur[c]["pos"] += PAULA / cur[c]["p"] * ftf[cur[c]["s"]] * 0.02
                cur[c]["ticks"] += 1
    for r in recs.values():
        r["g"] = "bank" if r["c"] == BANKCH else "main"
    allper = {}
    for r in recs.values():
        allper.setdefault(r["s"], set()).add(r["pmin"])
    # ---- the low frequencies taken out of each sample, then all scaled up to the range
    data = {}
    for s in sorted(allper):
        d = samples[s]["data"].astype(float) / 128.0
        loop = samples[s]["loop"]
        sos = signal.butter(2, HP, "high", fs=PAULA / float(np.median(sorted(allper[s]))), output="sos")
        if loop:
            ls, ll = loop
            f = signal.sosfiltfilt(sos, np.concatenate([d[:ls]] + [d[ls:ls + ll]] * 6))
            d = np.concatenate([f[:ls], f[ls + 2 * ll:ls + 3 * ll]])       # (a turn from the middle: it joins itself)
        else:
            d = signal.sosfiltfilt(sos, d)
        data[s] = d
    k = 0.98 / max(np.abs(d).max() for d in data.values())
    data = {s: d * k for s, d in data.items()}
    gc, gcdb = {}, {}

    def toprate(g, s):
        pm = min(r["pmin"] for r in recs.values() if r["g"] == g and r["s"] == s)
        if s in CFG["drums"]:
            return FM * pm / PAULA / ftf[s]                          # one stored sample a frame
        return min(1.0, TOP / 256.0 * FM * pm / PAULA / ftf[s])

    def make(g, s, rho):
        """Sample s for store g at rho stored bytes an original sample."""
        d, loop = data[s], samples[s]["loop"]
        if loop:
            ls, ll = loop
            LL = int(round(ll * rho))
            rho = LL / ll
            y, rho2 = resample(np.concatenate([d[:ls]] + [d[ls:ls + ll]] * 4), rho)
            assert abs(rho2 - rho) < 1e-9, (rho, rho2)
            ls2 = int(round(ls * rho))
            y = y[:ls2 + LL]
            info = {"loop": (ls2, LL)}
        else:
            need = max(r["pos"] for r in recs.values() if r["g"] == g and r["s"] == s)
            y, rho = resample(d, rho)
            y = y[:int(min(len(d), need + 8) * rho) + 1]
            # the tail that is silence once scaled: cut, with a short fade to rest
            a = np.abs(GAIN * 15.75 * y * samples[s]["vol"] / 64.0)
            w = np.sqrt(np.convolve(a ** 2, np.ones(TAILWIN) / TAILWIN, "same"))
            loud = np.flatnonzero(w >= (CFG["tailrms_bank"] if g == "bank" else TAILRMS))
            n = min(len(y), (loud[-1] + 1 if len(loud) else 0) + TAILFADE)
            gc[(g, s)] = len(y) - n
            gcdb[(g, s)] = (20 * np.log10(max(np.sqrt((a[n - TAILFADE:] ** 2).mean()), 1e-9) / w.max()), float(np.sqrt((a[n - TAILFADE:] ** 2).mean()))) if gc[(g, s)] else None
            y = y[:n].copy()
            if gc[(g, s)]:
                y[-TAILFADE:] *= np.linspace(1, 0, TAILFADE)
            info = {"loop": None}
        q = np.clip(np.round(64 + 63.5 * y), 1, 127).astype(np.uint8)
        info.update(q=q, n=len(q), ratio=rho * ftf[s], rho=rho, vol=samples[s]["vol"], top=toprate(g, s))
        return info

    smp = {"bank": {}, "main": {}, "hi": {}}
    for g, s in sorted(set((r["g"], r["s"]) for r in recs.values())):
        smp[g][s] = make(g, s, toprate(g, s))
    # ---- the bank: its least used samples at lower rates until all fit
    for s in reversed([x for x in BANKPRI if x in smp["bank"]]):
        over = sum(i["n"] for i in smp["bank"].values()) - BANKCAP
        if over > 0:
            f = max(MINSHRINK, (smp["bank"][s]["n"] - over - 2) / smp["bank"][s]["n"])
            for _ in range(8):
                smp["bank"][s] = make("bank", s, toprate("bank", s) * f)
                if sum(i["n"] for i in smp["bank"].values()) <= BANKCAP or f == MINSHRINK:
                    break
                f = max(MINSHRINK, f - 0.005)
    # ---- main RAM's spare bytes: higher-rate copies for the notes low enough to step through them
    for lo_g, hi_g, cap in (("main", "hi", MAINCAP),):
        for s in HICOPY:
            if s not in smp[lo_g]:
                continue
            free = cap - sum(i["n"] for g in (lo_g, hi_g) for i in smp[g].values())
            for mul in (2.0, 1.75, 1.5, 1.3):
                rho = min(1.0, toprate(lo_g, s) * mul)
                pthr = PAULA * ftf[s] * rho / (FM * TOP / 256.0)            # at this period the step through the copy is TOP
                mine = [r for r in recs.values() if r["g"] == lo_g and r["s"] == s and r["pmin"] >= pthr]
                if not mine or rho < 1.25 * toprate(lo_g, s):
                    continue
                for r in mine:
                    r["g"] = hi_g
                c = make(hi_g, s, rho)
                if c["n"] <= free:
                    smp[hi_g][s] = c
                    break
                for r in mine:
                    r["g"] = lo_g
    addr = 0
    for g in smp:
        for s in smp[g]:
            smp[g][s]["addr"] = addr
            addr += smp[g][s]["n"]
    use = {}
    for r in recs.values():
        u = use.setdefault((r["g"], r["s"]), [0, 0])
        u[0] += 1
        u[1] += r["ticks"]
    # ---- the events
    notes, vols, ev = [], set(), []
    cs, lastq, dead, pend = [None] * 4, [None] * 4, [False] * 4, [None] * 4
    dropped = {"bank channel volume changes": 0, "volumes rounded": 0, "volumes above the loudest": 0, "notes not played": 0}
    for ti, t in enumerate(ticks):
        e = []
        for x in t:
            c = x[1]
            if x[0] == "note":
                cs[c] = x[2]
                dead[c] = (c, x[2]) in DROP
                pend[c] = None
                if dead[c]:
                    e.append((c, None, 0))          # (it still ends what was sounding)
                    vols.add(0)
                    dropped["notes not played"] += 1
            if dead[c]:
                continue
            if x[0] == "per":
                e.append((c, "P", x[2]))
                continue
            v = x[-1]
            nat = samples[cs[c]]["vol"]
            if c == BANKCH:
                q = 8                               # the bank's channel has no volume table
                dropped["bank channel volume changes"] += x[0] == "vol" or v != nat
            else:
                q = quant(v, nat)
                dropped["volumes rounded"] += abs(q * nat / 8.0 - v) > 0.01
                dropped["volumes above the loudest"] += v * 8.0 / nat > QMAX + 1
            if x[0] == "note":
                kk = (cs[c], x[3], q, recs[(ti, c)]["g"])
                if kk not in notes:
                    notes.append(kk)
                e.append((c, notes.index(kk), q))
                vols.add(q)
                lastq[c] = q
                pend[c] = None
            else:
                pend[c] = q
        for c in range(4):
            if pend[c] is not None and (pend[c] == 0 or ti % VOLEVERY == 0):
                if pend[c] != lastq[c] and not any(x[0] == c and x[1] != "P" for x in e):
                    e.append((c, None, pend[c]))
                    vols.add(pend[c])
                    lastq[c] = pend[c]
                pend[c] = None
        ev.append(e)
    return {"smp": smp, "notes": notes, "rows": ev, "vols": sorted(vols | {8}), "tick": 0.02, "starts": starts, "dropped": dropped,
            "gc": gc, "gcdb": gcdb, "use": use, "order": order[:len(starts)],
            "orig": data, "oloop": {s: samples[s]["loop"] for s in data}, "svol": {s: samples[s]["vol"] for s in data}}


def song(npos=None):
    """The tune's samples and events, prepared as its configuration says."""
    return fixed() if CFG["prep"] == "fixed" else auto(npos)


def info(sg, note):
    """The stored sample that note (an index into sg's notes) is played from."""
    n = sg["notes"][note]
    return sg["smp"][n[0]] if CFG["prep"] == "fixed" else sg["smp"][n[3]][n[0]]


def exact(sg, g, s, p):
    """The exact step, in 256ths of a stored byte a frame, of sample s (in store g; fixed(): None) at period p."""
    return PAULA / p * (sg["smp"][s] if g is None else sg["smp"][g][s])["ratio"] / FM * 256


def step16(sg, g, s, p):
    return int(round(exact(sg, g, s, p)))

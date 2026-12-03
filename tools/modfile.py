"""Reads the MOD: its samples, and its events in play order.

Two formats: a 31-sample ProTracker file ("M.K."), as Woodland's is, and a
15-sample Soundtracker file, as Lost Patrol's is.  Two readings of the
patterns:

  rows()    a row of the tune at a time: notes, sample numbers, set volume
            (C), set speed (F) and position jump (B).  song.fixed() reads
            this
  ticks()   a tick at a time, with the effects that move within a row as
            well: finetune, volume slide (A), tone portamento (3), vibrato
            (4), each of the two with a volume slide (5, 6), note delay
            (EDx), pattern break (D).  song.auto() reads this
"""
import numpy as np

PAULA = 3546895.0            # the PAL Amiga's clock: a note of period p plays its sample at PAULA / p Hz
SINE = [0, 24, 49, 74, 97, 120, 141, 161, 180, 197, 212, 224, 235, 244, 250, 253, 255, 253, 250, 244, 235, 224, 212, 197, 180, 161, 141, 120, 97, 74, 49, 24]


def parse(path):
    """The MOD at path, whichever format it is."""
    return (parse31 if open(path, "rb").read()[1080:1084] == b"M.K." else parse15)(path)


def parse15(path):
    """({sample: data, vol, loop (start, length in bytes) or None}, the order, the patterns: 64 rows of four
    (sample, period, command, parameter))."""
    NS, ORDER = 15, 20 + 30 * 15            # (the song's length, a spare byte, 128 positions; then the patterns)
    d = open(path, "rb").read()
    order = list(d[ORDER + 2:ORDER + 2 + d[ORDER]])
    npat = max(d[ORDER + 2:ORDER + 130]) + 1
    pat0 = ORDER + 130
    samples = {}
    off = pat0 + npat * 1024
    for i in range(NS):
        h = d[20 + 30 * i:50 + 30 * i]
        ln = (h[22] << 8 | h[23]) * 2
        rs, rl = h[26] << 8 | h[27], (h[28] << 8 | h[29]) * 2
        if ln:
            samples[i + 1] = {"data": np.frombuffer(d[off:off + ln], np.int8).astype(np.int16), "vol": h[25], "loop": (rs, rl) if rl > 2 else None}
        off += ln
    pats = []
    for p in range(npat):
        rows = []
        for r in range(64):
            cells = []
            for c in range(4):
                b = d[pat0 + p * 1024 + r * 16 + c * 4:pat0 + p * 1024 + r * 16 + c * 4 + 4]
                cells.append(((b[0] & 0xF0) | (b[2] >> 4), ((b[0] & 15) << 8) | b[1], b[2] & 15, b[3]))
            rows.append(cells)
        pats.append(rows)
    return samples, order, pats


def rows(samples, order, pats):
    """(the rows in play order, each a list of (channel, sample, period, volume, volume only); the speed in
    ticks a row).  The tune ends at a jump back."""
    speed = 6
    out = []
    cur = [0, 0, 0, 0]
    pos = 0
    seen = set()
    while pos < len(order) and pos not in seen:
        seen.add(pos)
        jump = None
        for r in range(64):
            ev = []
            for c, (smp, per, cmd, par) in enumerate(pats[order[pos]][r]):
                if cmd == 15 and 0 < par < 32:
                    speed = par
                if smp:
                    cur[c] = smp
                vol = min(par, 64) if cmd == 12 else None
                if per and cur[c] in samples:
                    ev.append((c, cur[c], per, vol if vol is not None else samples[cur[c]]["vol"], False))
                elif vol is not None:
                    ev.append((c, 0, 0, vol, True))
                if cmd == 11:
                    jump = par
            out.append(ev)
            if jump is not None:
                break
        pos = pos + 1 if jump is None or jump <= pos else jump
    return out, speed


def parse31(path):
    """({sample: data, vol, ft (finetune, -8..7), loop (start, length in bytes) or None}, the order, the patterns:
    64 rows of four (sample, period, command, parameter))."""
    NS = 31
    d = open(path, "rb").read()
    assert d[1080:1084] == b"M.K."
    order = list(d[952:952 + d[950]])
    npat = max(d[952:1080]) + 1
    pat0 = 1084
    samples = {}
    off = pat0 + npat * 1024
    for i in range(NS):
        h = d[20 + 30 * i:50 + 30 * i]
        ln = (h[22] << 8 | h[23]) * 2
        rs, rl = (h[26] << 8 | h[27]) * 2, (h[28] << 8 | h[29]) * 2
        if ln:
            ft = h[24] & 15
            samples[i + 1] = {"data": np.frombuffer(d[off:off + ln], np.int8).astype(np.int16), "vol": h[25], "ft": ft - 16 if ft > 7 else ft,
                              "loop": (rs, rl) if rl > 2 else None}
        off += ln
    pats = []
    for p in range(npat):
        rows = []
        for r in range(64):
            cells = []
            for c in range(4):
                b = d[pat0 + p * 1024 + r * 16 + c * 4:pat0 + p * 1024 + r * 16 + c * 4 + 4]
                cells.append(((b[0] & 0xF0) | (b[2] >> 4), ((b[0] & 15) << 8) | b[1], b[2] & 15, b[3]))
            rows.append(cells)
        pats.append(rows)
    return samples, order, pats


def ticks(samples, order, pats, npos=None):
    """(the TICKS in play order, each a list of events; the speed in ticks a row; the tick each position starts
    at).  An event is ("note", channel, sample, period, volume), ("vol", channel, volume) or ("per", channel,
    period) (a slide or a vibrato: the sounding note's new period).  The tune ends at a jump back, or after npos
    positions."""
    speed = 6
    out, starts = [], []
    st = [dict(s=0, vol=0, per=0, base=0, target=0, pspd=0, vspd=0, vdep=0, vpos=0, on=False, evol=None, eper=None) for _ in range(4)]
    pos, row0 = 0, 0
    seen = set()
    while pos < len(order) and pos not in seen and (npos is None or len(starts) < npos):
        seen.add(pos)
        starts.append(len(out))
        jump = brk = None
        for r in range(row0, 64):
            cells = pats[order[pos]][r]
            for c, (smp, per, cmd, par) in enumerate(cells):
                if cmd == 15 and 0 < par < 32:
                    speed = par
            for t in range(speed):
                ev = []
                for c, (smp, per, cmd, par) in enumerate(cells):
                    ch = st[c]
                    tt = par & 15 if cmd == 14 and par >> 4 == 13 else 0      # (EDx: the note comes x ticks late)
                    if t == tt:
                        if smp and smp in samples:
                            ch["s"] = smp
                            ch["vol"] = samples[smp]["vol"]
                        if cmd == 12:
                            ch["vol"] = min(par, 64)
                        if per and cmd in (3, 5):
                            ch["target"] = per
                        elif per and ch["s"] in samples:
                            ch.update(per=per, base=per, vpos=0, on=True, evol=ch["vol"], eper=per)
                            ev.append(("note", c, ch["s"], per, ch["vol"]))
                    if t == 0:
                        if cmd == 3 and par:
                            ch["pspd"] = par
                        if cmd == 4:
                            if par >> 4:
                                ch["vspd"] = par >> 4
                            if par & 15:
                                ch["vdep"] = par & 15
                        if cmd not in (4, 6):
                            ch["per"] = ch["base"]          # (a vibrato ends: back to the note)
                        if cmd == 11:
                            jump = par
                        if cmd == 13:
                            brk = (par >> 4) * 10 + (par & 15)
                    if t > 0:
                        if cmd in (10, 5, 6):
                            ch["vol"] = max(0, min(64, ch["vol"] + (par >> 4 if par >> 4 else -(par & 15))))
                        if cmd in (3, 5) and ch["target"] and ch["base"]:
                            if ch["base"] < ch["target"]:
                                ch["base"] = min(ch["target"], ch["base"] + ch["pspd"])
                            else:
                                ch["base"] = max(ch["target"], ch["base"] - ch["pspd"])
                            ch["per"] = ch["base"]
                        if cmd in (4, 6) and ch["base"]:
                            d = SINE[(ch["vpos"] >> 2) & 31] * ch["vdep"] >> 7
                            ch["per"] = ch["base"] - d if ch["vpos"] & 0x80 else ch["base"] + d
                            ch["vpos"] = (ch["vpos"] + (ch["vspd"] << 2)) & 255
                    if ch["on"]:
                        if ch["vol"] != ch["evol"]:
                            ev.append(("vol", c, ch["vol"]))
                            ch["evol"] = ch["vol"]
                        if ch["per"] != ch["eper"]:
                            ev.append(("per", c, ch["per"]))
                            ch["eper"] = ch["per"]
                out.append(ev)
            if jump is not None or brk is not None:
                break
        row0 = brk if brk is not None and jump is None else 0
        pos = jump if jump is not None else pos + 1
        if jump is not None and jump <= pos - 0 and jump in seen:
            break
    return out, speed, starts

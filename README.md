# electron-audio

Sampled music on an Acorn Electron with no sound hardware added: the theme
from *Lost Patrol* (a 4-channel Amiga MOD, 175 seconds) mixed as it plays,
15,625 times a second, and put out through the ULA's single square-wave
channel at fifteen levels.

It needs an Electron with seven 16K banks of sideways RAM. It was developed
on an ElkSD128, which has exactly seven free.

| Disc | |
|---|---|
| `electron-lost-patrol-lpt3.ssd` | the player |
| `electron-lost-patrol-lpt3-f1.ssd` | the same, starting one ULA tick later |

These are the final build: the optimised samples and tables, with the pitch
and note fixes described below. They pass the emulator check over the whole
tune. This build had not yet been recorded on a real machine when this was
written (see "What has been verified"). The discs before these changes are
at commit
[`f9852c3`](https://github.com/ebenupton/electron-audio/tree/f9852c3).

| Result | |
|---|---|
| Model score, 40 to 70 s | 11.0 dB |
| Model score, whole tune | 9.9 dB (5 to 25 s: 7.6; 100 to 130 s: 9.9) |
| Pitch error of the tonal notes | 2.6 cents rms; 5% to 95% within ±4.3; worst about 11, on a low bass note |
| Notes dropped, stuck or too loud | none |
| Emulator check, whole tune | every trip matches the model |

Boot with SHIFT+BREAK. The loader lists the RAM banks it found, loads for a
while, and the screen goes dark: screen memory holds samples, so the palette
is set to black. BREAK stops it.

There are two discs because the player cannot tell which of two ticks the
ULA's output is high in (see below). One of them plays the tune; the other
cuts the tick that is already low, and is silent or nearly so. Which is which depends on nothing the program can read,
but the start is synchronised to the display, so on a given machine it
should be the same one every time.

## How the output is driven

The ULA's sound output is a flip-flop that toggles each time a counter runs
out. The counter ticks every 16 µs (32 cycles of the 2 MHz clock) and is
reloaded from `&FE06`. With `&FE06` = 0 the output toggles every tick: a
31.25 kHz square wave, one tick high and one low, which nobody can hear.
That is the carrier.

Bits 1 and 2 of `&FE07` select what the counter is for. Mode 01 is sound;
mode 11 holds the output low and stops the counter. Switching to 11 and back
(a "trip") therefore cuts a piece out of the output, and a test disc that
tried every width at every phase against the tick showed exactly what a trip
does. The tick clock is high from about 7 µs to 15.8 µs into each tick. A
trip that lies wholly inside that window gains a tick, one that contains all
of it loses a tick, and anything else simply removes the output for as long
as it overlaps a high tick, in steps of 1 µs (two cycles).

So: a trip that starts late in the low tick and ends 0.7 + j µs into the
high tick, for j = 0 to 14, removes that much of the pulse and nothing else.
That is fifteen pulse widths, set by where one write lands, and so fifteen
output levels at up to 31.25 kHz. It is about 6 dB quieter than driving the
output as a plain one-bit stream.

Two things follow from the hardware. The ticks are locked to the video, so a
player that starts at a fixed time after the display-end interrupt
(`src/vsync.asm`) meets them at the same phase on every boot. And every
access to main RAM (`&0000`-`&7FFF`, which includes the stack and zero page)
or to `&FExx` is slow: it waits for a clock phase and then takes two cycles,
while sideways RAM is fast. The player runs from sideways RAM with
interrupts off, uses no stack while it plays, and every path through it is
counted to the cycle.

## The frame

A frame is 128 cycles: two carrier periods, 64 µs. In it four voices' sample
pointers are stepped, a byte is fetched for each, they are summed, and the
first of the two pulses is cut to the level the sum selects. The second
pulse is left whole.

**A common block and fifteen variants.** The level has to be chosen by where
a write lands, not by a value, so the frame ends in a jump through a table
indexed by the sum (`JMP (table + sum)`) to one of fifteen variants, one for
each level, each with its cut-ending write in a different place. A copy of
the whole frame for each level cannot work, because all the state (pointers,
fractions, steps) lives in instruction operands and one copy cannot see what
another wrote. So the frame is one common block, which owns all the state,
and fifteen variants that differ only in where the write sits among work
that has no state of its own. Cycles in the variants turned out to be spare
and cycles in the common block scarce, so everything stateless was moved
into the variants.

The order of the instructions is found by exhaustive search
(`tools/lp128gen.py`): it places every item of work around the writes, with
the slow-access rule applied, and reports whether the frame fits 128 cycles.

**Events are held frames.** A sample pointer is a page and a low byte that
wraps, and the frame has no cycles to test for the wrap. So every page step
of every pointer is worked out in advance, by an exact model of the player,
and compiled with the notes into one stream of records: about 21,000 page
steps, 70.3 KB in all. The frame counts down in X. When it runs out, the
next frame is a held frame: it repeats the current level, moves no pointer,
and obeys one record (a count until the next one, and at most one byte: a
pointer's page, a step, a volume table and so on). There are 182 held
frames a second.

**The mixer in one bank.** A held frame fetches no samples, so the bank that
holds the mixer need not be mapped while it runs. The mixer, all its state
and channel 0's samples live in one bank. The stream lives in five others,
each of which begins with a copy of the reader and the record handlers at
the same addresses. A held frame pages to the stream bank, reads a record
there (the position in the stream is that bank's own state), pages back with
the count in X and the argument in Y, and applies it. Nothing is copied or
restored when the stream moves to its next bank, because the mixer never
moves. The other channels' samples fill main RAM up to `&7FFF`; a seventh
bank carries the bottom of that memory until the filing system has finished
with it. A voice in main RAM that is playing nothing reads the stack page
(`&0100`), which the start-up code fills with the silent value: the player
uses no stack, and this leaves everything from the end of the start-up
code to `&7FFF` for samples.

**Two frames, and drum mode.** Volume costs cycles: a voice with a volume
table needs four more than one that plays its sample as stored. The ordinary
frame has four variable-rate voices and tables on two of them. A drum is
always played at the rate it is stored at, and a voice that only ever steps
one sample a frame needs a single `INC`; that saving pays for a third table.
So there is a second frame, drum mode: three variable-rate voices, one
fixed-rate voice, three tables. Each mode has its own common block and
variants in the mixer's bank, and the song switches between them, 198 times,
with ordinary records: drum mode whenever a drum is sounding, the ordinary
frame when all three of the other channels are playing notes.

**The fifteenth level.** Entering a held frame costs a cycle (a taken
branch), which at some levels moves that one frame's cut a level up; the
model knows this and the compiler allows for it. At the deepest level a late
cut would run past the end of the tick and lose it, so for a while the
player used fourteen levels. Now the deepest level's variant sits in front
of its common block and ends with `BNE common`: the taken branch is the
normal path, and the event is the fall-through, after the write. An event
can no longer delay that cut, and all fifteen levels are used.

## Compromises

- The mixer takes the nearest stored sample: no interpolation. This is the
  limit on quality (see the figures below), not the output stage.
- Voices are five bits wide, so that twice the sum of four fits the jump
  table's index.
- A note on a voice with no volume table plays at the level it is stored at
  if it is loud enough for that to pass, and is otherwise left out. Channels
  are allocated to voices note by note to avoid this, and the cases left
  over are covered by two extra copies of the pad sample in main RAM (next
  two points). Over the whole tune no note is too loud and none is dropped.
- Two chord passages are written at one volume for a row and then another.
  For those there is a copy of the pad that is already scaled.
- The third note of a chord that fades in over eight rows (at 10.2 s) has no
  table free. It has a copy of the pad with the fade baked in, row by row,
  which it joins at the fade's second row, where the first row was silent
  anyway. Letting the note join part-way through, from the ordinary sample,
  was tried earlier and, on the real machine, was very noticeable.
- The samples are high-passed at 450 Hz: the Electron's speaker gives
  nothing below that, and the bass took most of the range.
- One pulse in two is cut, so the swing is half of what the carrier allows
  and there is a component at 15.6 kHz.
- The screen is dark while it plays.

Things that were tried and did not work or did not fit: a 160-cycle frame
(two and a half carrier periods); cutting both pulses of a 128-cycle frame
with four voices (14 cycles over); three volume tables with four
variable-rate voices; a voice that only ever plays at the mix rate, with no
second frame (four notes sound at once in a third of the rows); the NMOS
6502's undocumented opcodes (none adds to memory); and drums stepping
255/256 of a sample a frame, which cost 1.8 dB until they were made exact.

## Pitch, silent notes and space: what changed in the final build

An earlier optimised build was recorded on a real Electron. The recording
matched the model, so what was wrong in it was wrong in the compiler, and
comparing it with a plain Amiga rendering of the tune showed two faults.

**Notes at volume 0.** The tune starts 42 notes at volume 0 and never raises
them: it is how the composer cuts a channel. The compiler treated volume 0
as "no change needed", so on a voice with no table these played at the full
stored level, and they sounded as stuck notes. Such a note now only ends
what was on its channel, and a note that begins at volume 0 and rises later
is counted as needing a table.

**Pitch.** A held frame moves no sample pointer, and about 1.2% of frames
are held, so everything played 16 to 20 cents flat, and by an amount that
wandered with how busy the stream was. Each note's step is now raised to
make up for the held frames in that note's own life, as counted from an
earlier pass of the compiler (`data/lpt3-pmap.json`). Only lone held frames
count. A run of four or more, which is what happens at a row boundary when
several notes start, is a stall of a millisecond or two: a jump in phase,
not a change of pitch, and correcting for it as pitch would make the note
sharp for the rest of its life.

A step is a whole number of 256ths of a stored byte, so the correction can
only be as good as the rounding allows. The rates the tonal samples are
stored at, and the length of the pad's stored loop, are therefore chosen so
that the notes the tune uses most fall near whole steps
(`tools/lptune.py` prints the best choices). The pad's loop no longer has to
end on a page boundary: its pointer is set back by a record as it passes the
end, as was already done for its copy. The result is 2.6 cents rms.

**Space.** The silent page moved from `&7F00` to the stack page, and the
tails of samples that the tune never reads were cut (`tools/lpcov.py`
measures them; about 7 KB). That made room for the pad's second copy, the one
with the fade-in baked in, which restores the last note that used to be
dropped.

## The stored bytes, optimised

The compiler records which stored byte each voice reads in every one of the
2.7 million frames, which volume table it goes through and what level the
sum picks. None of that depends on the bytes' values. So an offline
optimiser (`tools/lpopt.py`) chooses every sample byte (34,212 of them),
every volume-table entry (16 tables of 32) and the level table to minimise
the error of the levels actually played against an ideal mix, weighted by
the Electron speaker's measured response combined with the ear's
sensitivity. The method is simulated annealing, then coordinate descent, on
the exact model of the player. It starts from the samples as computed at a
stored gain of 3.

The player's code and the stream of records are unchanged by it: only the
samples, the volume tables and the level table differ, and the result is
kept in `data/lpt3-opt.npz`.

On the model's score this takes the usual 40 to 70 s window from 9.8 dB to
11.0 dB, and the whole tune from 8.9 dB to 9.9 dB. (The optimised build
before the fixes above scored 8.8 dB and 8.5 dB.)

What it cannot fix is the position error of nearest-sample reading. Things
tried that did not help: refitting the target, a finer weighting, low-passed
starting samples, open-loop error feedback, and a different gain plan with
unclipped drums.

## What has been verified

**In the emulator.** `--check` boots the disc in a headless Electron and
compares every trip, its time and its width, with the model: 2,735,675
frames, the whole tune. Every one matches, for the final disc and for the
plain build. A shorter build (`--rows 40`) is also checked through the end
of the tune and into its repeat.

**On the real machine.** The build before this one (optimised bytes, without
the fixes above) was recorded on a real Electron with an ElkSD128. The
recording matched the model: no frames were lost, and what was left after
taking the model's output away was within 1.1 dB of the room's noise. That
is how the two faults described above were found, since they were in what
the compiler asked for and not in how the machine played it.

The final build, the one on these discs, passes in the emulator but had not
yet been recorded on hardware when this was written. One thing in it is new
to the real machine: reading silence from the stack page. Nothing should
write there while the player runs (interrupts are off and it uses no
stack), and the emulator agrees, but it is untested on the machine itself.

**In the model.** Signal against noise and aliasing over 40 to 70 s of the
tune, weighted by the speaker's measured response and the ear's: 11.0 dB.
On the same measure an earlier 256-cycle one-bit tracker scores 5.1 dB, and
this output stage fed a perfect mix would score 16.0 dB. Each build also
prints the pitch error of its tonal notes, which the score does not measure.

## Known limits

- One low bass note is about 11 cents out: at its step no nearby whole
  number is closer. The rest are within a few cents.
- At a busy row boundary several records run back to back and the output
  holds its level for up to 2.8 ms.
- The pad's fade-in copy is stored at a low rate (0.44 of the pad's) to fit,
  and its bytes are not optimised: `lpopt.py` leaves them as computed.
- The quality score compares the levels played with an ideal mix of the same
  notes at the same positions. It cannot see pitch, and it cannot see a
  wrong decision by the compiler about a note. That is why the build prints the pitch line, and why an independent
  comparison against a plain Amiga rendering of the MOD is needed after any
  change to the compiler. The tools for that comparison are not in this
  repository.

## Building

    python3 tools/lpt3.py                 # electron-lost-patrol-lpt3.ssd
    python3 tools/lpt3.py --flag 1        # electron-lost-patrol-lpt3-f1.ssd
    python3 tools/lpt3.py --check         # and run it in the emulator
    python3 tools/lpt3.py --rows 40 --check
    python3 tools/lpt3.py --score         # the model's figure
    python3 tools/lpt3.py --wav           # previews/lost-patrol-lpt3-sim.wav
    python3 tools/lpt3.py --plain         # without the optimised bytes

Both discs rebuild byte for byte with nothing set in the environment.
`--rows N` builds the first N rows of the song (a quick test: the disc goes
to `build/lpt/`). `--check` prints `RESULT: every trip matches the model`
when it does. Every build prints the notes' pitch error and a count of
records; for the whole tune the counts should include `'copy': 2`,
`'fade': 1` and `'silent': 42`, and no `'muted'` or `'loud'`.

The build takes its samples and tables from `data/lpt3-opt.npz`. `--plain`
uses the values the compiler computes instead, at a stored gain of 2, and
combines with the other options; its disc goes to
`build/lpt/lpt3-plain.ssd`. Setting `LPT_OPT` to another result file builds
from that (its disc also stays in `build/lpt/`).

### After a change to the event stream

Anything that changes which records are sent or when (the compiler, the
frames, a stored rate, the tune) moves the held frames, and so both the
pitch correction and the optimised bytes are out of date. In order:

1. Re-tune the pitch. Each pass reads the map, compiles and writes the
   factors it measured back:

       LPT_PMAP=build/lpt3/pmap.json python3 tools/lpt3.py --plain   # two or three times
       python3 tools/lptune.py
       cp build/lpt3/pmap.json data/lpt3-pmap.json

   The first pass (no file yet) raises every step by the same 0.92%. The
   passes do not settle exactly, because a corrected step moves the page
   steps a little; the pitch line stops improving after two or three
   (2.6 cents rms here), and any pass from then on will do. `lptune.py`
   then shows whether a different stored rate for a sample would do better
   (`RHO` and `LOOP` in `tools/lpt.py`); if one is changed, run the passes
   again.
2. If samples moved or changed length, check what is read:
   `LPT_TRIM=none LPT_FADER=0 python3 tools/lpcov.py` (untrimmed, the
   samples fit only without the fade-in copy). `data/lpt3-used.json` holds
   the bytes to keep of each sample in main RAM; the shipped values are
   about 64 bytes past the last offset read.
3. Re-optimise the stored bytes:

       python3 tools/lpopt.py log            # the read log and the reference: build/lpopt/log.npz
       rm -f build/lpopt/cur.npz
       python3 tools/lpopt.py run --temp 10 --sweeps 1400 --tabs 60 --lt 60
       python3 tools/lpopt.py run --sweeps 12 --lt 3
       python3 tools/lpopt.py score build/lpopt/cur.npz
       python3 tools/lpopt.py ship           # build/lpopt/cur.npz -> data/lpt3-opt.npz
       python3 tools/lpt3.py --check

   The first `run` is annealing from the computed values and the second is
   descent; each carries on from `build/lpopt/cur.npz`. A 1400-sweep run
   takes about 12 minutes. The bytes are visited in a random order, so a
   second run does not give the same file. `lpopt.py score` with no file
   gives the figures for the computed values at gain 3, and
   `lpopt.py score data/lpt3-opt.npz` the shipped ones. `LPOPT_OUT` names
   another folder than `build/lpopt`.

The optimised file is tied to the layout of the samples, and the build
refuses one made for another layout. It is not tied to the pitch map: a
build with a new map and old bytes runs, but scores worse than it should.

Needs Python 3 with numpy, scipy and numba, and
[beebasm](https://github.com/stardot/beebasm). `--check` also needs the
emulator in `clkh/` (see its README: it builds against a fork of Clock
Signal) and the Electron's MOS, BASIC and a DFS ROM. Paths are taken from the
environment:

| Variable | Default | What |
|---|---|---|
| `BEEBASM` | `~/elite-electron-tools/beebasm` | the assembler |
| `CLKH` | `clkh/build/clkh` | the emulator, for `--check` only |
| `ELK_ROMS` | `~/elite-electron-roms` | ROMs for the emulator |

Two more things a build uses are kept in `data/` so that it needs neither a
long search nor the emulator:

- `data/frames/`: the two frames, as found by the search.
  `python3 tools/lpframes.py` regenerates them (under a minute) by running
  `tools/lp128gen.py` with these flags, both with `LP128_XCNT=1 LP128_X0=3
  LP128_STCELL=1 LP128_PBFREE=1 LP128_SPLITCNT=1 LP128_SPLITPA=1`, and drum
  mode with `LP128_FIXV=2` as well. The flags are described at the top of
  `lp128gen.py`.
- `data/trim/lpt3.json`: the number of NOPs before the first frame that puts
  the writes at the right phase after the display sync (27). `--check`
  measures it and writes `build/lpt3/trim.json`, which is used in
  preference.

The values that were tuned for this tune are defaults in the tools and can
be overridden from the environment:

| Variable | Default | What |
|---|---|---|
| `LPT_PRE` | 3 (`--plain`: 2) | the stored samples' gain |
| `LPT_PITCH` | 1.0092 | the step correction for a note not in the pitch map |
| `LPT_PMAP` | `data/lpt3-pmap.json` | the pitch map; a file named here is rewritten by each build unless `LPT_PMAP_KEEP` is set |
| `LPT_RHO` | `1:0.9815,6:1.0315` | stored rates of tonal samples 1 and 6 |
| `LPT_LOOP` | `3:6508` | the pad's stored loop length, which sets its rate |
| `LPT_TRIM` | `data/lpt3-used.json` | the bytes kept of each main-RAM sample (`none`: all) |
| `LPT_COPYR` | 0.45439 | the rate of the pad's pre-scaled copy |
| `LPT_FADER` | 0.43749 | the rate of the pad's fade-in copy (0: no such copy) |

## Layout

    tools/lpt3.py       the player: generates the 6502, compiles the song,
                        writes the disc, checks it
    tools/lpt2.py       the layer below: the mixer in one bank, the records
    tools/lpt.py        the layer below that: samples, the compiler's model,
                        the start block, the emulator run, the score
    tools/lpopt.py      the optimiser of the stored bytes
    tools/lptune.py     which stored rates would put the notes nearest in tune
    tools/lpcov.py      how much of each stored sample the tune reads
    tools/lp128gen.py   the frame search
    tools/lpframes.py   runs it for the two frames
    tools/lprt.py       reads the song; the reference the score is measured
                        against
    tools/lp128.py      the model's output and score
    tools/lpref.py      a band-limited reference mix
    tools/weight.py     the speaker-and-ear weighting
    tools/modfile.py    reads the MOD
    tools/ssd.py        writes DFS disc images
    src/loader.asm      the loader
    src/vsync.asm       the display sync
    data/               the frames, the start-up trim, the optimised bytes
                        (lpt3-opt.npz), the pitch map (lpt3-pmap.json) and
                        the sample lengths kept (lpt3-used.json)
    clkh/               the headless emulator's source
    mods/               the tune

`lpt.py` and `lpt2.py` were earlier versions of the player and still
describe themselves that way; `lpt3.py` is built on them and is the only
one that is run.

## Earlier experiments

This repository used to hold three earlier players: a stored one-bit stream
(16 seconds of the tune), a 256-cycle one-bit tracker and a hybrid of the
two. They are in its history, at commit
[`852833b`](https://github.com/ebenupton/electron-audio/tree/852833b182915ef844d2add0b3f2e15614a66e11).

## Credits

**The music.** The theme from *Lost Patrol* (Ocean, 1990) is by Chris
Glaister. The MOD is included so that the discs can be rebuilt. The rights to
it are his and Ocean's successors'.

**Chris Evans (scarybeasts).** This project exists because of his BBC Micro
sample players, and in particular his November 2026 Stardot thread
"[New music: Lost Patrol, Supercars, Batman, Castle Master](https://stardot.org.uk/forums/viewtopic.php?t=34013)".
It began as an attempt to port that player to the Electron. Taken from him:

- the idea that a stock Acorn machine can play a four-channel MOD from a
  cycle-counted loop with nothing left to chance;
- the choice of tune;
- the habit of treating the emulator as ground truth and checking every write.

Not taken: his code, and his two central techniques. He builds 147 output
levels from the three SN76489 tone channels and holds two channels' sample
positions in VIA timers. The Electron has neither chip, so the output stage
here (run lengths written to the ULA once a tick) and the modulators in front
of it are new. His Lost Patrol disc was disassembled late on to see how it
prepares the samples. It keeps all four channels and every note, resamples the
one sample that plays faster than his mix rate, and stores the looped pad as
its loop alone at three quarters level. This player already resampled its
drums to the mix rate; the pad is stored whole.

**Dmitry_Milk.** His ZX Spectrum beeper engine
[CORE5](https://github.com/DmitryMilk/CORE5) was read for comparison. Nothing
from it is used, but it is the clearest account of the same problem on a
machine whose CPU can place an edge anywhere.

**Tools.** [beebasm](https://github.com/stardot/beebasm) (Rich Talbot-Watkins
and contributors) assembles everything. Verification runs on Thomas Harte's
[Clock Signal](https://github.com/TomHarte/CLK), through a headless Electron
harness. The discs were developed on an ElkSD128 running MMFS.

**Stardot.** The forum's collective knowledge of the Electron ULA, right and
wrong, was the starting point for the hardware experiments behind the output
scheme.

**Claude.** The design, the code and the analysis were produced with
Anthropic's Claude (Claude Code), working to my direction and to my ears.

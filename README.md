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

These carry the optimised samples and tables described below. They pass the
emulator check but have not yet been heard on a real machine; the discs
before that change are at commit
[`05916ea`](https://github.com/ebenupton/electron-audio/tree/05916ea), and
`--plain` rebuilds them.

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
and compiled with the notes into one stream of records: about 20,000 page
steps, 69.5 KB in all. The frame counts down in X. When it runs out, the
next frame is a held frame: it repeats the current level, moves no pointer,
and obeys one record (a count until the next one, and at most one byte: a
pointer's page, a step, a volume table and so on). There are 181 held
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
with it.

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
  if it is loud enough for that to pass, and is otherwise left out. Channels are allocated
  to voices note by note to avoid this. Over the whole tune no note is too
  loud and one is dropped: the third note of a chord during a fade-in, at
  10.2 s. Letting it join part-way through was tried and, on the real
  machine, was very noticeable.
- Two chord passages are written at one volume for a row and then another.
  For those a second copy of the pad sample, already scaled, is kept in main
  RAM.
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

## The stored bytes, optimised

The compiler records which stored byte each voice reads in every one of the
2.7 million frames, which volume table it goes through and what level the
sum picks. None of that depends on the bytes' values. So an offline
optimiser (`tools/lpopt.py`) chooses every sample byte (41,368 of them),
every volume-table entry (16 tables of 32) and the level table to minimise
the error of the levels actually played against an ideal mix, weighted by
the Electron speaker's measured response combined with the ear's
sensitivity. The method is coordinate descent, then simulated annealing, on
the exact model of the player. It starts from samples stored at gain 3 (the
plain build uses 2).

The player's code and the stream of records are unchanged: only the samples,
the volume tables and the level table differ, and the result is kept in
`data/lpt3-opt.npz`.

On the model's score this takes the usual 40 to 70 s window from 7.5 dB to
8.8 dB, and the whole tune from 7.0 dB to 8.5 dB.

What it cannot fix is the position error of nearest-sample reading. Things
tried that did not help: refitting the target, a finer weighting, low-passed
starting samples, open-loop error feedback, and a different gain plan with
unclipped drums.

## What has been verified

**In the emulator.** `--check` boots the disc in a headless Electron and
compares every trip, its time and its width, with the model: 2,735,675
frames, the whole tune. Every one matches, for the optimised disc as it did
for the plain one. A shorter build (`--rows 40`) is also checked through the
end of the tune and into its repeat.

**On the real machine.** An earlier build of this player has been heard on a
real Electron with an ElkSD128, and plays. The one fault reported was the
chord note that joined part-way; that was taken out and the pre-scaled copy
of the pad put in instead. The plain build includes that change and has so
far been verified in the emulator only. The optimised discs, which are the
ones here, have not yet been heard on the real machine either: they are
verified in the emulator only.

**In the model.** Signal against noise and aliasing over 40 to 70 s of the
tune, weighted by the speaker's measured response and the ear's: 8.8 dB
with the optimised bytes, 7.5 dB without. On the same measure an earlier
256-cycle one-bit tracker scores 5.1 dB, and this output stage fed a perfect
mix would score 16.0 dB.

## Building

    python3 tools/lpt3.py                 # electron-lost-patrol-lpt3.ssd
    python3 tools/lpt3.py --flag 1        # electron-lost-patrol-lpt3-f1.ssd
    python3 tools/lpt3.py --check         # and run it in the emulator
    python3 tools/lpt3.py --rows 40 --check
    python3 tools/lpt3.py --score         # the model's figure
    python3 tools/lpt3.py --wav           # previews/lost-patrol-lpt3-sim.wav
    python3 tools/lpt3.py --plain         # without the optimised bytes

Both discs rebuild byte for byte. `--rows N` builds the first N rows of the
song (a quick test: the disc goes to `build/lpt/`). `--check` prints
`RESULT: every trip matches the model` when it does.

The build takes its samples and tables from `data/lpt3-opt.npz`. `--plain`
uses the values the compiler computes instead, and combines with the other
options; its disc goes to `build/lpt/lpt3-plain.ssd` and is, byte for byte,
the one this repository held before the optimisation. Setting `LPT_OPT` to
another result file builds from that (its disc also stays in `build/lpt/`).

To run the optimisation again:

    python3 tools/lpopt.py log            # the read log and the reference: build/lpopt/log.npz
    python3 tools/lpopt.py start --pre 3  # the starting samples, at gain 3: build/lpopt/start.npz
    python3 tools/lpopt.py run --start build/lpopt/start.npz --sweeps 40 --lt 3
    python3 tools/lpopt.py run --temp 10 --sweeps 700 --tabs 60 --lt 60
    python3 tools/lpopt.py run --sweeps 12 --lt 3
    python3 tools/lpopt.py score build/lpopt/cur.npz
    python3 tools/lpopt.py ship           # build/lpopt/cur.npz -> data/lpt3-opt.npz
    python3 tools/lpt3.py --check

The first `run` is coordinate descent, the second annealing, the third
descent again; each carries on from `build/lpopt/cur.npz`. The bytes are visited in a
random order, so a second run does not give the same file: the one shipped
came from runs of these kinds, and one made afterwards by exactly these
commands scored 8.9 dB (40 to 70 s) and 8.5 dB (the whole tune). It takes
about ten minutes.
`lpopt.py score` with no file gives the plain build's figures, and
`lpopt.py score data/lpt3-opt.npz` the shipped ones.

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
  the writes at the right phase after the display sync. `--check` measures
  it and writes `build/lpt3/trim.json`, which is used in preference.

## Layout

    tools/lpt3.py       the player: generates the 6502, compiles the song,
                        writes the disc, checks it
    tools/lpt2.py       the layer below: the mixer in one bank, the records
    tools/lpt.py        the layer below that: samples, the compiler's model,
                        the start block, the emulator run, the score
    tools/lpopt.py      the optimiser of the stored bytes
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
    data/               the frames, the start-up trim and the optimised
                        bytes (lpt3-opt.npz)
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

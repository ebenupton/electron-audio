# electron-audio

Sampled music on an Acorn Electron with no sound hardware added: the theme
from *Lost Patrol* (a 4-channel Amiga MOD, 175 seconds) mixed as it plays,
15,625 times a second, and put out through the ULA's single square-wave
channel at fifteen levels.

It needs an Electron with seven 16K banks of sideways RAM. It was developed
on an ElkSD128, which has exactly seven free.

## The disc

`electron-lost-patrol.ssd`. Boot it with SHIFT+BREAK. The loader lists the
RAM banks it found and loads for about half a minute. Then the screen goes
dark (screen memory holds samples, so the palette is set to black) and the
machine plays three pips, pauses for a second, plays three more, pauses, and
so on round. One set is loud; the other is no more than faint clicks. **Press SPACE
in the pause after the loud pips**, and the tune starts. BREAK stops it.

If the wrong set is chosen the tune plays very quietly or not at all: press
BREAK and load again.

The choice is needed because the player cannot tell which of the carrier's
two ticks is the high one (see below). It cuts one tick in each period; if
that is the tick which is already low, almost nothing comes out. Each set of
pips cuts one of the two ticks, as the player would, so the loud set is the
choice that plays.

| Result | |
|---|---|
| Model score against a band-limited reference | 11.0 dB at 40 to 70 s; 9.9 dB over the whole tune |
| Model score against an Amiga 500-style reference | 9.7 dB at 40 to 70 s; 8.7 dB over the whole tune |
| Pitch error of the tonal notes | 2.6 cents rms; 5% to 95% within ±4.3; worst about 11, on a low bass note |
| Notes dropped, stuck or too loud | none |
| Emulator check, whole tune | every trip matches the model |
| Real machine | an earlier build recorded and matched to the model; this disc run with the picker working, heard and filmed |

"Where it stands" says what the two references are, and "How it is checked"
what has and has not been tried on a real machine.

The same description as an illustrated page, with a slider that moves the
cut, is in [`docs/index.html`](docs/index.html) (open it in a browser).

## The output stage: a carrier with one cut in each period

The sound hardware is a counter and a flip-flop in the ULA. The counter ticks
every 16 µs and, with 0 written once to `&FE06`, the flip-flop toggles on
every tick: a 31.25 kHz square wave, above hearing.

Bits in `&FE07` select the ULA's mode, and a short trip from sound mode to
another mode and back gates the output low. A write can land on any 1 MHz
edge, so the ends of a trip can be placed in 1 µs steps. The player makes one
trip in each carrier period. It starts late in the low tick, where it removes
nothing, and ends 0.7 + j µs into the high tick, with j from 0 to 14. What is
left of the pulse is the output sample: fifteen levels, 1 µs (two processor
cycles) apart.

![One carrier period: the trip starts late in the low tick and ends part-way into the high tick, cutting the head off the output pulse](docs/cut.svg)

A trip is only safe at the right phase. The ULA's internal tick clock is high
from about 7 to 15.8 µs into each tick, and a trip must cover one end of that
pulse and no more, or a tick is gained or lost. The tick is locked to the
video timing, so the loader synchronises to the display before the player
starts, and from then on every write falls on a known cycle. What it cannot
tell is which of the two carrier ticks is the high one, which is why the disc
asks.

## The mixer: one frame of 128 cycles

A frame is two carrier periods, a mix rate of 15,625 Hz. In it the player
fetches four sample bytes, adds them, steps four pointers and makes one trip.
Samples are stored already scaled so that the sum of four needs no further
arithmetic: the sum is the low byte of an indirect jump.

A frame is one common block followed by one of fifteen variants, reached
through a jump table indexed by the sum. The variants do the same work in the
same time and differ only in where the write that ends the trip sits. The
jump table is therefore the map from sum to output level.

![The 128-cycle frame: a common block, then one of fifteen variants in which the write that ends the trip sits at one of fifteen positions](docs/frame.svg)

- **State lives in operands.** A voice's pointer is the address field of the
  instruction that fetches its sample. Its fractional position and its step
  are the immediate operands of an add. There are no variables and no
  subroutine calls.
- **Slow memory is costed exactly.** Any access to main RAM or the ULA waits
  for a slower clock phase; sideways RAM does not. A generator
  (`tools/lp128gen.py`) lays out every path, prices each access at the phase
  where it falls, and searches for an arrangement that takes exactly 128
  cycles. Cycles are scarce in the common block and spare in the variants,
  which mostly wait, so stateless work is placed there.
- **Volume comes from tables or from the stored bytes.** A plain voice adds
  its byte as stored. A table voice reads its byte into Y and adds an entry
  of a 64-byte volume table chosen by the instruction's operand.
- **Two frames.** The ordinary frame has four variable-rate voices and two
  table voices. The drum frame gives one voice a fixed step of exactly one
  sample, which needs only an `INC`, and spends the saving on a third table.
  The player switches frames whenever a drum sounds.

### The ordinary frame in full

The common block and the variant for level 7, as generated. The left column is
the cycle at which each instruction starts, on the generator's count; the
right is what it costs where it falls. A fetch from main RAM costs 5 or 6
where the same fetch from sideways RAM costs 4.

```
.commonA
   66  .f0A  LDA &0100         5  ; voice 0: main RAM, as stored
   71  .f1A  ADC SMPB          4  ; voice 1: the mixer's own bank, a fast fetch
   75  .f2A  LDY &0100         6  ; voice 2: its byte indexes a table (waits a cycle)
   81  .v2A  ADC VOL, Y        4
   85  .f3A  LDY &0100         6  ; voice 3: likewise (waits a cycle)
   91  .v3A  ADC VOL, Y        4
   95        LDY #OFF          2
   97        STA jvA + 1       4  ; the sum picks this frame's variant
101  .fr0A LDA #0            2  ; voice 0: fraction (operand)
103  .st0A ADC #127          2  ; plus step (operand)
105        BCC nc0_cA        2  ; no carry: a stub does SEC : JMP back, also 8
107        INC f0A + 1       6  ; carry: next sample
113        STA fr0A + 1      4
117  .fr1A LDA #0            2  ; voice 1
119  .st1A ADC #127          2
121        BCC nc1_cA        2
123        INC f1A + 1       6
129        STA fr1A + 1      4
133  .fr2A LDA #0            2  ; voice 2: its store is left to the variant
135  .st2A ADC #127          2
137        BCC nc2_cA        2
139        INC f2A + 1       6
145  .ctailA
             STY ULA_MC        6  ; the trip begins (waits a cycle)
151        LDY #ON           2
153  .jvA  JMP (VTABA + sum) 5

.V7A                              ; level 7 of 0 to 14
158        STA fr2A + 1      4  ; voice 2's fraction, carried here in A
162        LDA frc3A         4  ; voice 3: fraction and step in cells
166        ADC stc3A         4
170        DEX               2  ; frames until the next event
172        STY ULA_MC        5  ; the trip ends: where this sits is the level
177        BEQ S_v7A         2  ; zero: an event is due
179        STA frc3A         4
183        BCC nc3_v7A       2
185        INC f3A + 1       6
191        JMP commonA       3  ; 66 + 128 = 194
```

Both ways through a pointer step take eight cycles and both leave the carry
set, so every add has a known carry coming in and the stored step is one less
than the real one. This frame has no idle cycle anywhere.

### The drum frame in full

```
.commonB
   66  .f0B  LDY &0100         5  ; voice 0: main RAM, through a table
   71  .v0B  LDA VOL, Y        4
   75  .f1B  ADC SMPB          4  ; voice 1: the mixer's own bank
   79  .f2B  LDY &0100         6  ; voice 2: the drum, through a table (waits a cycle)
   85  .v2B  ADC VOL, Y        4
   89  .f3B  LDY &0100         6  ; voice 3: through a table (waits a cycle)
   95  .v3B  ADC VOL, Y        4
   99        LDY #OFF          2
101        STA jvB + 1       4
105        LDA frc3B         4  ; voice 3: fraction and step in cells
109        ADC stc3B         4
113        BCC nc3_cB        2
115        INC f3B + 1       6
121        STA frc3B         4
125  .fr0B LDA #0            2  ; voice 0
127  .st0B ADC #127          2
129        BCC nc0_cB        2
131        INC f0B + 1       6
137        STA fr0B + 1      4
141  .fr1B LDA #0            2  ; voice 1: store and carry are left to the variant
143  .st1B ADC #127          2
145  .ctailB
             STY ULA_MC        6  ; the trip begins
151        LDY #ON           2
153  .jvB  JMP (VTABB + sum) 5

.V7B
158        STA fr1B + 1      4
162        BCC nc1_v7B       2
164        INC f1B + 1       6
170        DEX               2
172        STY ULA_MC        5  ; the trip ends
177        BEQ S_v7B         2
179        INC f2B + 1       6  ; the drum voice: one sample a frame, nothing else
185        NOP : NOP : NOP   6  ; the drum frame's only idle cycles
191        JMP commonB       3  ; 66 + 128 = 194
```

Voice 2 has no fraction and no add, only the `INC` in the variant. That is
what pays for the third table fetch in the common block.

### All fifteen variants, one line each

Each line is a variant's normal path in order; all but one end with a jump
back to the common block, left off here. `BCC/INC` is the eight-cycle pointer
step. Read down the `STY ULA_MC` write: it moves two cycles later with each
level, and the generator reorders the other work around it.

**Ordinary frame**

```
V0   STY ULA_MC │ STA fr2+1 │ LDA frc3 │ ADC stc3 │ STA frc3 │ BCC/INC f3+1 │ DEX │ BEQ
V1   DEX │ STY ULA_MC │ BEQ │ STA fr2+1 │ LDA frc3 │ ADC stc3 │ STA frc3 │ BCC/INC f3+1
V2   STA fr2+1 │ STY ULA_MC │ LDA frc3 │ ADC stc3 │ STA frc3 │ BCC/INC f3+1 │ DEX │ BEQ
V3   STA fr2+1 │ DEX │ STY ULA_MC │ BEQ │ LDA frc3 │ ADC stc3 │ STA frc3 │ BCC/INC f3+1
V4   STA fr2+1 │ LDA frc3 │ STY ULA_MC │ ADC stc3 │ STA frc3 │ BCC/INC f3+1 │ DEX │ BEQ
V5   STA fr2+1 │ LDA frc3 │ DEX │ STY ULA_MC │ BEQ │ ADC stc3 │ STA frc3 │ BCC/INC f3+1
V6   STA fr2+1 │ LDA frc3 │ ADC stc3 │ STY ULA_MC │ STA frc3 │ BCC/INC f3+1 │ DEX │ BEQ
V7   STA fr2+1 │ LDA frc3 │ ADC stc3 │ DEX │ STY ULA_MC │ BEQ │ STA frc3 │ BCC/INC f3+1
V8   STA fr2+1 │ LDA frc3 │ ADC stc3 │ STA frc3 │ STY ULA_MC │ BCC/INC f3+1 │ DEX │ BEQ
V9   STA fr2+1 │ LDA frc3 │ ADC stc3 │ STA frc3 │ DEX │ STY ULA_MC │ BEQ │ BCC/INC f3+1
V10  STA fr2+1 │ LDA frc3 │ ADC stc3 │ STA frc3 │ DEX │ BEQ │ STY ULA_MC │ BCC/INC f3+1
V11  STA fr2+1 │ LDA frc3 │ ADC stc3 │ BCC/INC f3+1 │ DEX │ STY ULA_MC │ BEQ │ STA frc3
V12  STA fr2+1 │ LDA frc3 │ ADC stc3 │ STA frc3 │ BCC/INC f3+1 │ STY ULA_MC │ DEX │ BEQ
V13  STA fr2+1 │ LDA frc3 │ ADC stc3 │ STA frc3 │ BCC/INC f3+1 │ DEX │ STY ULA_MC │ BEQ
V14  STA fr2+1 │ LDA frc3 │ ADC stc3 │ STA frc3 │ BCC/INC f3+1 │ DEX │ NOP │ STY ULA_MC │ BNE common
```

**Drum frame**

```
V0   STY ULA_MC │ STA fr1+1 │ BCC/INC f1+1 │ INC f2+1 │ DEX │ BEQ │ NOP×3
V1   DEX │ STY ULA_MC │ BEQ │ STA fr1+1 │ BCC/INC f1+1 │ INC f2+1 │ NOP×3
V2   STA fr1+1 │ STY ULA_MC │ BCC/INC f1+1 │ INC f2+1 │ DEX │ BEQ │ NOP×3
V3   STA fr1+1 │ DEX │ STY ULA_MC │ BEQ │ BCC/INC f1+1 │ INC f2+1 │ NOP×3
V4   STA fr1+1 │ DEX │ BEQ │ STY ULA_MC │ BCC/INC f1+1 │ INC f2+1 │ NOP×3
V5   STA fr1+1 │ INC f2+1 │ STY ULA_MC │ BCC/INC f1+1 │ DEX │ BEQ │ NOP×3
V6   STA fr1+1 │ BCC/INC f1+1 │ STY ULA_MC │ INC f2+1 │ DEX │ BEQ │ NOP×3
V7   STA fr1+1 │ BCC/INC f1+1 │ DEX │ STY ULA_MC │ BEQ │ INC f2+1 │ NOP×3
V8   STA fr1+1 │ BCC/INC f1+1 │ DEX │ BEQ │ STY ULA_MC │ INC f2+1 │ NOP×3
V9   STA fr1+1 │ BCC/INC f1+1 │ INC f2+1 │ STY ULA_MC │ DEX │ BEQ │ NOP×3
V10  STA fr1+1 │ BCC/INC f1+1 │ INC f2+1 │ DEX │ STY ULA_MC │ BEQ │ NOP×3
V11  STA fr1+1 │ BCC/INC f1+1 │ INC f2+1 │ DEX │ BEQ │ STY ULA_MC │ NOP×3
V12  STA fr1+1 │ BCC/INC f1+1 │ INC f2+1 │ DEX │ BEQ │ NOP │ STY ULA_MC │ NOP×2
V13  STA fr1+1 │ BCC/INC f1+1 │ INC f2+1 │ DEX │ BEQ │ NOP×2 │ STY ULA_MC │ NOP
V14  STA fr1+1 │ BCC/INC f1+1 │ INC f2+1 │ DEX │ BEQ │ NOP×3 │ STY ULA_MC
```

When the count in X reaches zero the `BEQ` is taken, and a tail finishes
whatever follows it in that line before going to the event code. A taken
branch costs a cycle more, so where the write comes straight after the `BEQ`
(V10 in the ordinary frame; V4, V8 and V11 in the drum frame) a frame that
leaves for an event plays one level up, and the model knows it. The deepest
cut cannot afford that: in the ordinary frame V14 sits directly in front of
the common block and ends with the write followed by `BNE common`, so the
branch is the normal path and nothing can delay the write.

### Events and held frames

The frame can only increment a pointer's low byte, which wraps. Everything
else is an event: a pointer moving to its next page, a note starting, a
volume table changing, a loop turning, a switch of frame. The frame counts
down to the next event in X. When the count runs out it takes a held frame:
the last cut is repeated, no pointer moves, and the frame's time is spent
obeying one record of two or three bytes. About 182 frames a second are held.

### Memory

- **The mixer's bank** of sideways RAM holds both frames, the tables and the
  event handlers (6 KB), and channel 0's samples (10 KB), which are fast to
  fetch from there.
- **Five stream banks** hold the 70,000 bytes of event records. A held frame
  pages one in, reads a record with code that sits at the same addresses in
  every bank, and pages back.
- **Main RAM** from the end of the start-up code to `&7FFF` holds the other
  samples. Idle voices read a page of silence kept in the stack page, which
  nothing else uses once the player is running.
- **A seventh bank** carries the low part of main memory, and the code that
  plays the pips, while the loader is still using that memory itself.

## The offline pipeline

The Electron does no decision-making. The build turns the MOD file into
sample memory and an event stream, using an exact model of the player.

1. **Prepare the samples.** Each sample is filtered and resampled to its
   stored rate. Drums are stored at the mix rate so they step by exactly one.
   Tonal samples are stored at rates chosen so that the tune's common notes
   fall close to whole steps, and the pad's loop length is chosen the same
   way. Bytes the tune never reaches are trimmed.
2. **Make the pre-scaled copies.** The tune's pad chords need three notes at
   reduced volume but the ordinary frame has two tables. Two extra copies of
   the pad carry their volume changes in their bytes, one of them a whole
   fade-in, and play on the plain voice.
3. **Compile the song.** The compiler walks the tune row by row, gives each
   note a voice (a table voice if its volume differs from the stored one, the
   fixed-rate voice for a drum), chooses the frame, and runs the model
   forward frame by frame. Wherever the model says a pointer wraps or a note
   changes, it emits a record. A note the tune starts at volume 0 simply
   silences its channel.
4. **Correct the pitch.** No pointer moves in a held frame, so held frames
   lower the pitch of whatever is sounding. A second pass counts the lone
   held frames inside each note's life and rounds that note's 8-bit step from
   its exact pitch with that correction. Runs of held frames at row
   boundaries are stalls of up to 2.8 ms, not changes of pitch, and are left
   out of the count.
5. **Optimise what the mixer reads.** The model gives the address every voice
   reads in every frame. Against a band-limited rendering of the same notes,
   simulated annealing (`tools/lpopt.py`) adjusts the stored sample bytes,
   the volume-table entries and the sum-to-level map to minimise the error,
   weighted by the measured response of the Electron's speaker and by the
   ear's sensitivity. This costs nothing at run time.
6. **Build the disc.** The loader fills the banks and parks the low part of
   main memory in a spare bank until it has finished using that memory
   itself. The pips follow, and then the start code: it synchronises to the
   display, fills the stack page with silence and jumps in.

## How it is checked

- **Against the model.** A cycle-accurate emulator runs the disc for the
  whole song (`--no-picker --check`). All 2,735,675 trips fall on the right
  cycle with the level the model predicts. The shipped disc is run the same
  way with SPACE pressed in the pause after each set of pips in turn
  (`--check-picker`): each set cuts the tick it should, the player starts on
  the tick chosen, and again every trip matches.
- **Against an independent rendering.** The model's output was compared with
  a plain Amiga-style rendering of the MOD that shares nothing with the
  compiler, for loudness over time and for pitch. The tools for that are not
  in this repository.
- **Against the machine.** An earlier build with optimised bytes was recorded
  on a real Electron and aligned with the model: no frame was lost in 163
  seconds, and what the model could not explain was within 1.1 dB of the
  room's noise. The final build, as shipped, has been run on a real Electron: one
  set of pips is loud, the other is no more than faint clicks, and SPACE
  after the loud set starts the tune. That run was heard and filmed, not
  measured against the model. The clicks are the wrong tick being heard: a
  cut starts 5.5 µs before the tick it shortens, and on the wrong tick that
  start trims the tail of the high tick before it. The player does this
  identically in every frame, so in the tune it is silent, and the pips cut
  every period from the same moment, so within a pip it is silent too; only
  the start and end of each pip sound. An earlier form of the pips cut some
  periods and not others, and its wrong set was plainly audible as quiet
  pips.

## Where it stands

The model score is signal against noise and aliasing: the part of the
model's output that follows a reference against the part that does not,
weighted by the measured response of the Electron's speaker and by the ear.
The reference is a rendering of the same notes at the positions the player
itself reaches, so the score cannot see a wrong pitch or a wrong note; the
build prints the pitch error separately. Two references have been used.

| Reference | Shipped bytes | Bytes as computed |
|---|---|---|
| Band-limited: the original samples interpolated smoothly | 11.0 dB at 40 to 70 s; 9.9 dB whole tune | 9.8 dB; 8.9 dB |
| Amiga 500-style: each sample value held flat until the next, as Paula does | 9.7 dB at 40 to 70 s; 8.7 dB whole tune | 8.7 dB; 7.9 dB |

"Bytes as computed" are the compiler's own values at the shipped gain
(`lpopt.py score` gives the first row's figures for them).

The first is what `--score` prints and what the optimiser minimises. The
second is the more faithful: it is how the tune sounded on the machine it was
written for, and the first counts the Amiga's own stair-steps as error. The
tool that makes the second is not in this repository.

The optimiser's gain, about 1 dB on either reference, is noise shaping. It
moves error to frequencies that the weighting counts for less and leaves the
signal as it was. It exists only under the speaker weighting, so it is worth
as much as the measurement of the speaker and no more.

On the band-limited reference the same output stage fed a perfect mix scores
about 16 dB at 40 to 70 s. The gap belongs to the mixer: it reads the nearest
stored sample with no interpolation, and the frame has no cycles left for
better.

## Known limits

- One low bass note is about 11 cents out: at its step no nearby whole
  number is closer. The rest are within a few cents.
- At a busy row boundary several records run back to back and the output
  holds its level for up to 2.8 ms.
- The kick and the snare are stored band-limited at the mix rate, so the
  images that an Amiga adds to them between 5.6 and 7 kHz are absent.
- The pad's fade-in copy is stored at a low rate (0.44 of the pad's) to fit,
  and its bytes are not optimised: `lpopt.py` leaves them as computed.
- A wrong decision by the compiler about a note changes no score. After any
  change to the compiler the output needs comparing with an independent
  rendering of the MOD.

## Building

    python3 tools/lpt3.py                        # electron-lost-patrol.ssd
    python3 tools/lpt3.py --check-picker         # ... run in the emulator, SPACE after each set of pips
    python3 tools/lpt3.py --no-picker            # no pips: the player starts by itself
    python3 tools/lpt3.py --no-picker --flag 1   # ... on the other tick
    python3 tools/lpt3.py --no-picker --check    # ... run in the emulator, every trip against the model
    python3 tools/lpt3.py --score                # the model's figures (band-limited reference)
    python3 tools/lpt3.py --wav                  # the model's output: previews/lost-patrol.wav
    python3 tools/lpt3.py --plain                # with the bytes as computed, not the optimised ones
    python3 tools/lpt3.py --rows 40 --no-picker --check     # the first 40 rows only: a quick test

The disc rebuilds byte for byte. Only the first command writes it; every
other build stays in `build/lpt3/`. `--check` prints
`RESULT: every trip matches the model` when it does, and `--check-picker`
prints `RESULT: each choice starts the player on its tick and every trip
matches the model`. Every build prints the notes' pitch error and a count of
records; for the whole tune the counts should include `'copy': 2`,
`'fade': 1` and `'silent': 42`, and no `'muted'` or `'loud'`.

`--plain` uses the values the compiler computes, at a stored gain of 2
instead of 3 (at 3, without the optimiser, they clip too much).
`--opt FILE` builds from another result of the optimiser.

Needs Python 3 with numpy, scipy and numba, and
[beebasm](https://github.com/stardot/beebasm). The emulator checks also need
the emulator in `clkh/` (see its README: it builds against a fork of Clock
Signal) and the Electron's MOS, BASIC and a DFS ROM. Paths are taken from the
environment:

| Variable | Default | What |
|---|---|---|
| `BEEBASM` | `~/elite-electron-tools/beebasm` | the assembler |
| `CLKH` | `clkh/build/clkh` | the emulator |
| `ELK_ROMS` | `~/elite-electron-roms` | ROMs for the emulator |

Two things a build uses are kept in `data/` so that it needs neither a search
nor the emulator:

- `data/frames/`: the two frames, as found by the search.
  `python3 tools/lp128gen.py` makes them again (a few seconds).
- `data/lpt3-trim.json`: the number of NOPs before the first frame that puts
  the writes at the right phase after the display sync (27).
  `--no-picker --check` measures it and writes `build/lpt3/trim.json`, which
  is used in preference. The pips are aligned to the same sync by `SELPAD`
  in `tools/lpt.py`; `--check-picker` reports the phase they land on.

The values tuned for this tune are constants at the top of `tools/song.py`
(stored rates, the pad's loop length) and `tools/lpt2.py` (the pitch
correction, the rates of the pad's two copies).

### After a change to the event stream

Anything that changes which records are sent or when (the compiler, the
frames, a stored rate, the tune) moves the held frames, and so both the
pitch correction and the optimised bytes are out of date. In order:

1. Re-tune the pitch. Each pass reads the map, compiles and writes the
   factors it measured back:

       rm -f build/lpt3/pmap.json
       python3 tools/lpt3.py --plain --pmap build/lpt3/pmap.json   # three times
       cp build/lpt3/pmap.json data/lpt3-pmap.json
       python3 tools/lptune.py

   The first pass (no file yet) raises every step by the same 0.92%. The
   passes do not settle exactly, because a corrected step moves the page
   steps a little; the pitch line stops improving after two or three
   (2.6 cents rms here), and any pass from then on will do. `lptune.py`
   then shows whether a different stored rate for a sample would do better;
   if one is changed, run the passes again.
2. If samples moved or changed length, check what is read:
   `python3 tools/lpcov.py --whole`. `data/lpt3-used.json` holds the bytes
   to keep of each sample in main RAM; the shipped values are about 64 bytes
   past the last offset read.
3. Re-optimise the stored bytes:

       python3 tools/lpopt.py log            # the read log and the reference: build/lpopt/log.npz
       rm -f build/lpopt/cur.npz
       python3 tools/lpopt.py run --temp 10 --sweeps 1400 --tabs 60 --lt 60
       python3 tools/lpopt.py run --sweeps 12 --lt 3
       python3 tools/lpopt.py score build/lpopt/cur.npz
       python3 tools/lpt3.py --opt build/lpopt/cur.npz --no-picker --check
       python3 tools/lpopt.py ship           # build/lpopt/cur.npz -> data/lpt3-opt.npz
       python3 tools/lpt3.py

   The first `run` is annealing from the computed values and the second is
   descent; each carries on from `build/lpopt/cur.npz`. A 1400-sweep run
   takes about a quarter of an hour and reaches the shipped figures; 40
   sweeps (with `--tabs 20 --lt 20`) take a minute and come within 0.1 dB. The bytes are visited in a random order, so a
   second run does not give the same file. `lpopt.py score` with no file
   gives the figures for the computed values at gain 3, and
   `lpopt.py score data/lpt3-opt.npz` the shipped ones.

The optimised file is tied to the layout of the samples, and the build
refuses one made for another layout. It is not tied to the pitch map: a
build with a new map and old bytes runs, but scores worse than it should.

## Layout

    electron-lost-patrol.ssd   the disc
    tools/lpt3.py       the program: generates the player's 6502, builds the
                        disc, runs the checks
    tools/lpt2.py       the compiler: the song as event records, by an exact
                        model of the player
    tools/lpt.py        the scaling of the stored bytes, the start code and
                        the pips, the disc, the emulator run
    tools/song.py       reads the song and prepares its samples
    tools/lpref.py      the band-limited reference and the score
    tools/weight.py     the speaker-and-ear weighting
    tools/lpopt.py      the optimiser of the stored bytes
    tools/lptune.py     which stored rates would put the notes nearest in tune
    tools/lpcov.py      how much of each stored sample the tune reads
    tools/lp128gen.py   the frame search
    tools/modfile.py    reads the MOD
    tools/ssd.py        writes DFS disc images
    src/loader.asm      the loader
    src/vsync.asm       the display sync
    data/               the frames, the start-up trim, the optimised bytes
                        (lpt3-opt.npz), the pitch map (lpt3-pmap.json) and
                        the sample lengths kept (lpt3-used.json)
    docs/               the illustrated account
    clkh/               the headless emulator's source
    mods/               the tune

## Earlier experiments

This repository used to hold three earlier players: a stored one-bit stream
(16 seconds of the tune), a 256-cycle one-bit tracker and a hybrid of the
two. They are in its history, at commit
[`852833b`](https://github.com/ebenupton/electron-audio/tree/852833b182915ef844d2add0b3f2e15614a66e11).

## Credits

**The music.** The theme from *Lost Patrol* (Ocean, 1990) is by Chris
Glaister. The MOD is included so that the disc can be rebuilt. The rights to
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
here (a steady carrier with one cut in each period) is new.

**Dmitry_Milk.** His ZX Spectrum beeper engine
[CORE5](https://github.com/DmitryMilk/CORE5) was read for comparison. Nothing
from it is used, but it is the clearest account of the same problem on a
machine whose CPU can place an edge anywhere.

**Tools.** [beebasm](https://github.com/stardot/beebasm) (Rich Talbot-Watkins
and contributors) assembles everything. Verification runs on Thomas Harte's
[Clock Signal](https://github.com/TomHarte/CLK), through a headless Electron
harness. The disc was developed on an ElkSD128 running MMFS.

**Stardot.** The forum's collective knowledge of the Electron ULA, right and
wrong, was the starting point for the hardware experiments behind the output
scheme.

**Claude.** The design, the code and the analysis were produced with
Anthropic's Claude (Claude Code), working to the direction and the ears of
the project's owner, from whom many of the key ideas came.

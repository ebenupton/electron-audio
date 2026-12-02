# electron-audio

Sampled music from an Acorn Electron with no sound hardware added: the theme
from *Lost Patrol*, a four-channel Amiga MOD, 175 seconds, mixed as it plays
at 15,625 Hz and put out through the ULA's one square-wave channel at fifteen
levels.

It needs seven 16K banks of sideways RAM.

| | |
|---|---|
| Output | 15 levels, 1 µs apart, on a 31.25 kHz carrier |
| Mixer | four voices in 128 cycles |
| Signal over error against an Amiga 500 reference, whole tune | 10.2 dB weighted, 11.3 dB flat |
| Pitch error of the tonal notes | 2.6 cents rms; worst 11.4 |
| Emulator, whole tune | all 2,735,675 trips match the model |

This build has been run in a cycle-accurate emulator and checked trip for
trip. It has not been played on a real Electron; an earlier build with the
same output stage has, picker included.

[`docs/index.html`](docs/index.html) is the same account with figures and a
slider that moves the cut.

## Running the disc

Boot `electron-lost-patrol.ssd` with SHIFT+BREAK. The loader lists the RAM
banks it found and loads for half a minute. The screen then goes black
(screen memory holds samples) and the machine plays three pips, pauses for a
second, plays three more, and so on round. One set is loud. **Press SPACE in
the pause after the loud pips.** The tune plays once.

After the other set the tune is all but silent: load again.

## The output stage cuts one carrier pulse in two

With 0 in `&FE06` the ULA's sound flip-flop toggles on every 16 µs tick of
its counter: a 31.25 kHz square wave, above hearing. Leaving sound mode
(`&FE07`) gates the output low. The player makes one such trip a frame. The
trip lasts 6 + j µs and takes the first 0.7 + j µs off a high tick, j from 0
to 14; what is left of the pulse is the sample. A write to the ULA lands on a
1 MHz edge, so the levels are 1 µs, two processor cycles, apart.

![One carrier period: the trip starts late in the low tick and ends part-way into the high tick](docs/cut.svg)

The ticks are locked to the video, so the start code synchronises to the
display to the cycle and every later write falls on a known one. The player
cannot tell which of the carrier's two ticks is the high one, and a cut in
the low tick removes nothing. Each set of pips cuts one tick; SPACE starts
the player on the tick whose pips came before it.

## The mixer is one frame of 128 cycles

A frame fetches four sample bytes, adds them, steps four pointers and makes
the trip. Stored bytes are scaled so that their sum is the low byte of an
indirect jump: no arithmetic follows the adds.

![The 128-cycle frame: a common block, then one of fifteen variants](docs/frame.svg)

The jump lands in one of fifteen variants. They do the same work in the same
time and differ in where the write that ends the trip sits, so the jump table
is the map from sum to level: one level for every three sums, two for the
levels either side of rest, clipped at the ends.

- **State lives in operands.** A voice's pointer is the address field of its
  fetch; its fraction and step are immediate operands. No variables, no
  subroutines.
- **Slow memory is costed exactly.** Main RAM and the ULA wait for a slower
  clock phase; sideways RAM does not. `tools/framesearch.py` searches every
  order of the work for one that takes exactly 128 cycles.
- **Volume is a table or the stored byte.** A plain voice adds its byte. A
  table voice reads its byte into Y and adds an entry of a volume table.
- **Two frames.** The ordinary frame has four variable-rate voices and two
  tables. The drum frame steps one voice by exactly one sample, an `INC`,
  and spends the saving on a third table.

The ordinary frame's common block and its variant for level 7, with the cycle
each instruction starts at (`lpt3.py --listing 7`):

```
       .commonA
   66        .f0A LDA &0100          ; voice 0: main RAM
   71        .f1A ADC SMPB           ; voice 1: the mixer's own bank, a cycle or two faster
   75        .f2A LDY &0100          ; voice 2: its byte indexes a volume table
   81        .v2A ADC VOL, Y
   85        .f3A LDY &0100          ; voice 3: likewise
   91        .v3A ADC VOL, Y
   95        LDY #OFF
   97        STA jvA + 1             ; the sum picks the variant
  101        .fr0A LDA #0            ; voice 0: fraction (operand)
  103        .st0A ADC #127          ; plus step (operand)
  105        BCC nc0_cA              ; no carry: a stub does SEC : JMP back, also 8 cycles
  107        INC f0A + 1             ; carry: the next sample
  113        STA fr0A + 1
  117        .fr1A LDA #0            ; voice 1
  119        .st1A ADC #127
  121        BCC nc1_cA
  123        INC f1A + 1
  129        STA fr1A + 1
  133        .fr2A LDA #0            ; voice 2: its store is left to the variant
  135        .st2A ADC #127
  137        BCC nc2_cA
  139        INC f2A + 1
       .ctailA
  145        STY ULA_MC              ; the trip begins
  151        LDY #ON
  153  .jvA JMP (VTABA + sum)
       .V7A
  158        STA fr2A + 1
  162        LDA frc3A               ; voice 3: fraction and step in memory cells
  166        ADC stc3A
  170        DEX                     ; frames until the next event
  172        STY ULA_MC              ; the trip ends: where this sits is the level
  177        BEQ S_v7A               ; an event is due
  179        STA frc3A
  183        BCC nc3_v7A
  185        INC f3A + 1
  191        JMP commonA             ; 66 + 128 = 194
```

Both ways through a pointer step take eight cycles and leave the carry set,
so every add meets a known carry and the stored step allows for it.

The drum frame at the same level:

```
       .commonB
   66        .f0B LDY &0100         ; voice 0: main RAM, through a table
   71        .v0B LDA VOL, Y
   75        .f1B ADC SMPB          ; voice 1: the mixer's own bank
   79        .f2B LDY &0100         ; voice 2: the drum, through a table
   85        .v2B ADC VOL, Y
   89        .f3B LDY &0100         ; voice 3: through a table
   95        .v3B ADC VOL, Y
   99        LDY #OFF
  101        STA jvB + 1            ; the sum picks the variant
  105        LDA frc3B              ; voice 3: fraction and step in memory cells
  109        ADC stc3B
  113        BCC nc3_cB
  115        INC f3B + 1
  121        STA frc3B
  125        .fr0B LDA #0           ; voice 0
  127        .st0B ADC #127
  129        BCC nc0_cB
  131        INC f0B + 1
  137        STA fr0B + 1
  141        .fr1B LDA #0           ; voice 1: its store and carry are left to the variant
  143        .st1B ADC #127
       .ctailB
  145        STY ULA_MC             ; the trip begins
  151        LDY #ON
  153  .jvB JMP (VTABB + sum)
       .V7B
  158        STA fr1B + 1
  162        BCC nc1_v7B
  164        INC f1B + 1
  170        DEX
  172        STY ULA_MC             ; the trip ends
  177        BEQ S_v7B              ; an event is due
  179        INC f2B + 1            ; the drum: one sample a frame, nothing else
  185        NOP : NOP : NOP        ; the drum frame's only idle cycles
  191        JMP commonB            ; 66 + 128 = 194
```

Voice 2 has no fraction and no add, only the `INC` in the variant, which pays
for the third table fetch in the common block.

### All fifteen variants, one line each

A variant's normal path in order (`lpt3.py --variants`); the jump back to the
common block is left off and `BCC/INC` is the eight-cycle pointer step. The
`STY ULA_MC` write moves two cycles later with each level and the search
reorders the other work around it.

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

Level 14 of the ordinary frame sits directly in front of the common block and
ends with the write and `BNE common`, so nothing can delay its write.

### Events are obeyed in held frames

The frame can only increment a pointer's low byte. A pointer's next page, a
note, a volume table, a loop's wrap and a change of frame are events. X
counts frames to the next one; at zero the frame holds its level, moves no
pointer and spends its time obeying one record of one to three bytes. 182
frames a second are held. Where the write follows the `BEQ` directly (level
10 in the ordinary frame; 4, 8 and 11 in the drum frame) the frame that
leaves for an event plays one level up, and the model knows it.

### Memory

| Where | What |
|---|---|
| The mixer's bank | both frames, the tables and the handlers (6,144 bytes); channel 0's samples (9,934) |
| Five stream banks | 70,329 bytes of records, read by code at the same addresses in every bank |
| Main RAM to `&7FFF` | the other samples; idle voices read a silent page in the stack page |
| A seventh bank | main RAM from `&0200` to `&1DFF` and the picker, until the loader has finished with low memory |

## The build decides everything in advance

The compiler is an exact model of the player.

1. **Samples** (`song.py`). Each is high-passed at 450 Hz, below which the
   speaker gives little, and the bass at 300 Hz, which keeps its tail above
   the level steps. Each is then resampled. Drums are stored at the mix rate.
   Tonal samples are stored at rates that put the tune's notes near whole
   steps. Bytes the tune never reads are dropped.
2. **Copies.** The pad's chords need three reduced volumes and the ordinary
   frame has two tables. Two more copies of the pad carry their volumes in
   their bytes, one of them a fade-in, and play on the plain voice.
3. **Song** (`compiler.py`). The compiler walks the rows, gives each note a
   voice, picks the frame and runs the model forward, emitting a record
   wherever the player needs one.
4. **Pitch.** No pointer moves in a held frame, so held frames flatten what
   is sounding. Each note's step is raised by the share of lone held frames
   in its life (`data/pitch.json`). Runs of four or more are stalls and are
   left out.
5. **Bytes** (`optimise.py`). The model gives the address every voice reads
   in every frame. Annealing, then descent, moves the stored bytes towards
   an Amiga 500 playing the same notes at the player's own positions: each
   sample value held until the next, as Paula holds it. The error is
   weighted by the Electron's measured response and the ear, and normalised
   passage by passage so that the quiet opening counts. A hard trust region
   holds every byte within two steps of its computed value and every 16
   bytes within 0.25 dB of their computed energy. 13.9% of the bytes move.
6. **Disc** (`common.py`, `src/loader.asm`). The loader finds the banks,
   fills and checksums them, and hands over to the pips and the start code.

## Checks

- **Emulator, no picker** (`--no-picker --check`). Every trip of the tune
  falls on its cycle at the model's level.
- **Emulator, the disc** (`--check-picker`). SPACE is pressed after each set
  of pips in turn. Each set cuts its own tick, the player starts on the tick
  chosen, and every trip matches again.
- **The optimiser** reproduces the bytes in `data/bytes.npz` exactly, in
  half a minute.
- A battery of per-instrument measures runs on tools outside this repository.
- So does a comparison with an independent Amiga rendering of the MOD.

## Quality figures

`optimise.py score`: the power of the Amiga 500 reference over the power of
the model's departure from it, frame by frame, in dB.

| | Whole tune | 0 to 10 s | 40 to 70 s |
|---|---|---|---|
| Shipped bytes, weighted | 10.23 | 4.94 | 10.41 |
| Shipped bytes, flat 300 to 6000 Hz | 11.26 | 6.40 | 11.23 |
| Bytes as computed, weighted | 9.95 | 4.70 | 9.98 |
| Bytes as computed, flat | 11.17 | 6.30 | 11.08 |

The reference follows the player's own positions, so these figures cannot
see a wrong pitch, a late note or a dropped one; the build prints pitch
separately and the record counts show no note muted. They see nothing above
half the mix rate. The weighting rests on one recording of one Electron from
one microphone position.

## Limits

- The tune plays once: the last stream bank is not chained back to the first.
  The player then crashes with the carrier uncut, which is silence.
- The mixer reads the nearest stored sample, with no interpolation.
- The level table clips: levels 0 and 14 take 1.1% and 1.2% of frames.
- At a busy row up to 21 held frames run together and the output holds for
  1.3 ms.
- Volumes 55, 39 and 23 are played as 56, 40 and 24 to save tables.
- The kick and the pad's fade-in copy keep their bytes as computed.

## Building

    python3 tools/lpt3.py                        # electron-lost-patrol.ssd
    python3 tools/lpt3.py --check-picker         # ... in the emulator, SPACE after each set of pips
    python3 tools/lpt3.py --no-picker --check    # no pips; every trip against the model
    python3 tools/lpt3.py --rows 40 --no-picker --check    # the first 40 rows: a quick test
    python3 tools/lpt3.py --wav                  # the model's output: previews/lost-patrol.wav
    python3 tools/lpt3.py --listing 7            # both frames with cycle counts
    python3 tools/lpt3.py --variants             # every variant, one line each

The disc rebuilds byte for byte. Only the first command writes it; other
builds stay in `build/lpt3/`. A passing check prints `RESULT: every trip
matches the model`, or `RESULT: each choice starts the player on its tick and
every trip matches the model`.

Needs Python 3 with numpy, scipy and numba, and
[beebasm](https://github.com/stardot/beebasm). The checks also need the
emulator in `clkh/` (see its README) and the Electron's MOS, BASIC and a DFS
ROM.

Paths come from the environment: `BEEBASM` (default
`~/elite-electron-tools/beebasm`), `CLKH` (`clkh/build/clkh`) and `ELK_ROMS`
(`~/elite-electron-roms`).

### Regenerating the data

    python3 tools/framesearch.py                 # data/frames: the two frames
    python3 tools/optimise.py log                # the read log and the reference
    python3 tools/optimise.py run                # build/optimise/cur.npz
    python3 tools/optimise.py score build/optimise/cur.npz
    python3 tools/optimise.py ship               # -> data/bytes.npz

A change to the compiler, the frames, a stored rate or the tune moves the
held frames, and the pitch map and the bytes with them. In order:

1. Pitch. Run `python3 tools/lpt3.py --pmap build/lpt3/pmap.json` three
   times from no file and copy the file to `data/pitch.json`: each pass
   writes back the factors it measured. `tools/tune.py` shows whether
   another stored rate would do better.
2. Lengths. `python3 tools/used.py --whole` gives the last offset read of
   each sample, for `data/used.json`.
3. Bytes, as above. The build refuses bytes made for another layout.
4. Trim. `--no-picker --check` measures the NOPs that put the first trip at
   the right phase: `build/lpt3/trim.json`, for `data/trim.json`.

## Layout

    electron-lost-patrol.ssd   the disc
    tools/lpt3.py          generates the player's 6502, builds the disc, runs the checks
    tools/compiler.py      the song as event records, by an exact model of the player
    tools/common.py        constants, byte scaling, the start code and pips, the disc, the emulator run
    tools/song.py          the MOD's samples prepared, and its rows
    tools/optimise.py      chooses the stored bytes against the Amiga 500 reference
    tools/framesearch.py   the search for the two 128-cycle frames
    tools/tune.py, used.py     which stored rates tune best; how much of each sample is read
    tools/modfile.py, ssd.py   read the MOD; write the disc image
    src/                   the loader and the display sync
    data/                  the stored bytes, the frames, the pitch map, the lengths kept, the trim,
                           and the Electron's response (from a recording of an earlier build)
    docs/, clkh/, mods/    the illustrated account, the headless emulator, the tune

## Credits

**The music.** The theme from *Lost Patrol* (Ocean, 1990) is by Chris
Glaister. The MOD is included so that the disc can be rebuilt. The rights are
his and Ocean's successors'.

**Chris Evans (scarybeasts).** The project began as a port of his BBC Micro
sample player, described in the Stardot thread
"[New music: Lost Patrol, Supercars, Batman, Castle Master](https://stardot.org.uk/forums/viewtopic.php?t=34013)".
Taken from him: a stock Acorn machine playing a four-channel MOD from a
cycle-counted loop, the choice of tune, and the emulator as ground truth for
every write. His code and his two central techniques are absent: he builds
his levels from the SN76489's three tone channels and holds sample positions
in VIA timers, and the Electron has neither chip. The cut carrier is this
project's own.

**Others.** Dmitry_Milk's ZX Spectrum beeper engine
[CORE5](https://github.com/DmitryMilk/CORE5) was read for comparison; nothing
from it is used. [beebasm](https://github.com/stardot/beebasm) (Rich
Talbot-Watkins and contributors) assembles everything. The checks run on
Thomas Harte's [Clock Signal](https://github.com/TomHarte/CLK). The Stardot
forum's knowledge of the Electron's ULA was the starting point for the output
stage.

**Claude.** The design, the code and the analysis were produced with
Anthropic's Claude (Claude Code), to the direction and the ears of the
project's owner, from whom many of the key ideas came.

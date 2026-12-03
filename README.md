# electron-audio

Sampled music from an Acorn Electron with no sound hardware added: two
four-channel Amiga MODs, mixed as they play at 15,625 Hz and put out through
the ULA's one square-wave channel at fifteen levels.

| | Lost Patrol | Woodland |
|---|---|---|
| Tune | the theme from *Lost Patrol* (Ocean, 1990), Chris Glaister | world 1 of *Superfrog* (Team17, 1993), Allister Brimble |
| Disc | `electron-lost-patrol.ssd` | `electron-woodland.ssd` |
| Length | 175.1 s, played once | 234.2 s, looped |
| Signal over error against an Amiga 500 reference, whole tune | 10.2 dB weighted, 11.3 dB flat | 8.8 dB weighted, 10.0 dB flat |
| Pitch error of the tonal notes | 2.6 cents rms; worst 11.4 | 3.2 cents rms; worst 11.6 |
| Emulator, whole tune | all 2,735,675 trips match the model | all 3,660,032 trips match the model |

Both players put out 15 levels, 1 µs apart, on a 31.25 kHz carrier, and mix
four voices in 128 cycles. Each disc needs seven 16K banks of sideways RAM.

Both discs have been played on a real Electron (3 December 2026). Woodland's
disc has since had its two titles changed and nothing else.
`recordings/lost-patrol.wav` (175.6 s) and `recordings/woodland.wav`
(234.4 s) are those takes: 48 kHz mono, a RØDE PodMic USB in front of the
Electron's speaker. Each recording's envelope follows the model for the whole
tune and Woodland's loop restarts on time. This is a timing check and no
listening verdict.

SPACE is released as the tune starts, and the key's click is cut from both
files: Woodland's first 0.3 s is taken from its second pass, and Lost
Patrol's first 0.2 s is room tone, which costs the attack of its first note.

One tool tree builds both. `--tune lost-patrol` or `--tune woodland` on any
tool, or `$TUNE`, selects the tune; the default is `lost-patrol`.

[`docs/index.html`](docs/index.html) is the same account with figures and a
slider that moves the cut.

## Running a disc

Boot the disc with SHIFT+BREAK. The loader lists the RAM banks it found and
loads for half a minute.
The screen then goes black (screen memory holds samples) and the machine
plays three pips, pauses for a second, plays three more, and so on round. One
set is loud. **Press SPACE in the pause after the loud pips.** Lost Patrol
plays once and ends in silence. Woodland goes round until BREAK.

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
  and spends the saving on a third table. Lost Patrol's player has both and
  changes frame 198 times. Woodland's player has the ordinary frame alone:
  the drum frame bought it nothing.

The ordinary frame's common block and its variant for level 7, with the cycle
each instruction starts at (`lpt3.py --listing 7`). Both players have this
code:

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

Lost Patrol's drum frame at the same level:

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

**Drum frame** (Lost Patrol)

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
note, a volume table, a change of pitch, a loop's wrap and a change of frame
are events. X counts frames to the next one; at zero the frame holds its
level, moves no pointer and spends its time obeying one record of one to
three bytes. Lost Patrol holds 182 frames a second and Woodland 195. Where
the write follows the `BEQ` directly (level 10 in the ordinary frame; 4, 8
and 11 in the drum frame) the frame that leaves for an event plays one level
up, and the model knows it.

## The stream is linear in Lost Patrol and stored by pattern in Woodland

The records lie in stream banks and are read by code at the same addresses in
every bank. A handler's first half runs in the stream bank and pages the
mixer's bank back; its second half is at the same address there.

**Lost Patrol** is one run of 31,945 records, 70,329 bytes, through five
stream banks of 58 pages. Each bank ends with a `BANK` record that names the
next. The last names the seventh bank, which holds no stream, so the tune
plays once.

**Woodland** stores each pattern once. Its 31 positions play 18 patterns, and
the build makes 18 blocks: 25,370 records in 55,874 bytes serve the 45,568
held frames of a pass, in 234 of the 300 pages of five block banks.

- **The order** is a stream in a bank of its own. For each position it has
  two records: `SETP`, the page at which the block starts, and `CALL`, the
  block's bank. The loader fills in the bank numbers.
- **A block** is entered through `ENT`, the first record of its bank, which
  puts the bank's readers at the page `SETP` named. It ends with its bank's
  `BANK` record, which goes back to the order.
- **The loop.** The order's last record names the order's own bank. Its
  first page sets every state byte of the player, so the second pass starts
  as the first did.
- **Entries.** One copy of a block has to serve every position that plays
  it. The first block, and a block whose pattern follows more than one
  pattern in the order, starts by cutting every note and setting every state
  byte. Nine positions are entered with notes sounding and 25 notes are cut
  short there in each pass.
- **Shorter records.** A wait of 255 frames is a one-byte record (1,885
  stored), and a change of volume table sends only the address bytes that
  change.

## Lost Patrol's stored rates are given and Woodland's follow its notes

`tools/tunes.py` holds what differs between the tunes.

| | Lost Patrol | Woodland |
|---|---|---|
| Preparation (`song.py`) | `fixed()`: rates and lengths given in `tunes.py` | `auto()`: rates set by each sample's highest note, tails trimmed |
| Events | a row at a time, 2,500 frames | a tick at a time, 312.5 frames, with slides and vibrato |
| Volumes | 0 to 64 | eighths of the sample's own volume |
| Frames | ordinary and drum | ordinary |
| Stream | linear | blocks and an order |
| High-pass, at a sample's median pitch | 450 Hz; the bass 300 Hz | 300 Hz |
| Samples the optimiser leaves as computed | the kick | none |
| Pitch map | an input | made in four passes from nothing |

**The mixer-bank voice has no volume table.** Voice 1 fetches from the
mixer's own bank, a cycle or two faster than from main RAM, and adds its byte
as stored. It plays channel 0 in both tunes. In Woodland that is the channel
whose volume changes least.

**Lost Patrol.** Drums are stored at the mix rate, a stored byte a frame.
Tonal samples are stored at rates that put the tune's notes near whole steps.
The kept lengths of three one-shots are configuration: the tune reads no
further. The pad's chords need three reduced volumes and the ordinary frame
has two tables, so two more copies of the pad carry their volumes in their
bytes, one of them a fade-in, and play on a voice with no table.

**Woodland.** A sample is stored at the rate at which its highest note steps
246/256 of a stored byte a frame, and no faster than the MOD has it. Channel
0's copies go in the mixer's bank; all five fit at their own rates. The other
channels' copies go in main RAM.

- **Tail trimming.** A one-shot ends where the rms of its scaled bytes over
  32 bytes falls under one 5-bit step (1.2 steps in the mixer's bank), with a
  fade of 16 bytes. 3,752 bytes are cut.
- **High-rate second copies.** Main RAM's spare bytes hold second copies of
  samples 10, 8 and 9 at twice the rate, or at the MOD's own rate where that
  is less. A note low enough to step through the copy plays from it: 514
  notes.

| Store | Sample | Stored bytes per original sample | Bytes | Tail cut | Notes |
|---|---|---|---|---|---|
| Mixer's bank | 1 | 1.000 | 2,539 | 307 | 8 |
| | 3 | 0.804 | 3,263 | 64 | 38 |
| | 4 (loop) | 0.943 | 3,561 | | 801 |
| | 5 | 0.538 | 1,855 | 395 | 172 |
| | 6 | 0.804 | 974 | 619 | 79 |
| Main RAM | 1 | 1.000 | 2,723 | 123 | 98 |
| | 2 (loop) | 0.606 | 2,748 | | 166 |
| | 3 | 0.605 | 2,465 | 39 | 279 |
| | 5 | 0.572 | 2,234 | 158 | 180 |
| | 6 | 0.677 | 845 | 497 | 181 |
| | 7 | 1.000 | 579 | 269 | 283 |
| | 8 | 0.482 | 1,449 | 446 | 223 |
| | 9 | 0.482 | 745 | 24 | 142 |
| | 10 (loop) | 0.512 | 4,526 | | 180 |
| Main RAM, high rate | 10 (loop) | 1.000 | 8,846 | | 125 |
| | 8 | 0.964 | 3,044 | 745 | 181 |
| | 9 | 0.964 | 1,472 | 66 | 208 |

## Memory

**Lost Patrol**

| Where | What |
|---|---|
| The mixer's bank | both frames, the tables and the handlers (6,144 bytes); a silent page and channel 0's two samples (9,934); 306 bytes free |
| Five stream banks | 70,329 bytes of records, after 1,536 bytes of code in each |
| Main RAM to `&7FFF` | the pad's two copies and the other channels' five samples; 79 bytes free; idle voices read a silent page in the stack page |
| A seventh bank | main RAM from `&0200` to `&1DFF` and the picker, until the loader has finished with low memory |

**Woodland**

| Where | What |
|---|---|
| The mixer's bank | the frame, the tables and the handlers (3,840 bytes); a silent page and channel 0's five samples (12,448); 96 bytes free |
| Five block banks | 18 blocks in 234 pages, after 1,024 bytes of code in each |
| The order's bank | the order; main RAM from `&0200` to `&1DFF` and the picker, until the loader has finished with low memory |
| Main RAM to `&7FFF` | nine samples (18,314 bytes) and the three high-rate copies (13,362); 259 bytes free; idle voices read a silent page in the stack page |

## The build decides everything in advance

The compiler is an exact model of the player.

1. **Samples** (`song.py`). Each is high-passed, scaled and resampled as its
   tune's preparation says.
2. **Song** (`compiler.py`). The compiler walks the rows or ticks, gives each
   note a voice, picks the frame and runs the model forward, emitting a
   record wherever the player needs one.
3. **Pitch.** No pointer moves in a held frame, so held frames flatten what
   is sounding. Each note's step is raised by the share of lone held frames
   in its life (`data/<tune>/pitch.json`). Runs of four or more are stalls
   and are left out. A pass of `lpt3.py --pmap` measures the factors and
   writes them back. Woodland's map is four passes from no file. Lost
   Patrol's passes fall into a cycle of two, so its map is an input.
4. **Bytes** (`optimise.py`). The model gives the address every voice reads
   in every frame. Annealing, then descent, moves the stored bytes towards
   an Amiga 500 playing the same notes at the player's own positions: each
   sample value held until the next, as Paula holds it. The error is
   weighted by the Electron's measured response and the ear, and normalised
   passage by passage so that a quiet passage counts as much as a loud one.
   A hard trust region holds every byte within two steps of its computed
   value and every 16 bytes within 0.25 dB of their computed energy. 13.9%
   of Lost Patrol's bytes move and 9.2% of Woodland's
   (`data/<tune>/bytes.npy`).
5. **Trim.** The emulator measures the NOPs that put the first trip at the
   right phase after the display sync (`data/<tune>/trim.json`): 27 in both
   tunes.
6. **Disc** (`common.py`, `src/loader.asm`). The loader finds the banks,
   fills and checksums them, and hands over to the pips and the start code.

## The scripts rebuild each disc and compare it byte for byte

    ./build.sh lost-patrol            # or ./build-lost-patrol.sh
    ./build.sh woodland               # or ./build-woodland.sh
    ./build.sh woodland --quick       # the disc from the committed data only

`build.sh TUNE` regenerates the tune's data in `build/regen/TUNE`, builds the
disc from it, runs both emulator checks and compares the disc and every
regenerated file with the committed ones. It prints `PASS` or stops at the
first failure or difference. `--quick` builds the disc from the committed
data and compares that.

| Stage | Lost Patrol | Woodland |
|---|---|---|
| Pitch map | copied: an input | four passes of `lpt3.py --pmap` from nothing |
| Kept lengths | `used.py --whole --check`: the tune reads no further than the lengths in `tunes.py` | none: the lengths come from the notes |
| Bytes | `optimise.py log`, `run`, `ship` | the same |
| Trim, and every trip against the model | `lpt3.py --no-picker --check` | the same |
| The disc, SPACE after each set of pips | `lpt3.py --check-picker` | the same |
| Compared with the committed files | the disc, `bytes.npy`, `trim.json` | the disc, `pitch.json`, `bytes.npy`, `trim.json` |

Lost Patrol's pitch map and kept lengths are given and checked. Everything
else in both tunes is made again from the MOD and compared.

## Checks

- **Emulator, no picker** (`--no-picker --check`). Every trip of the tune
  falls on its cycle at the model's level: 2,735,675 in Lost Patrol,
  3,660,032 in Woodland. Woodland's run goes on into the second pass, and
  the 1,924,340 frames of it that the run reaches match the first.
- **Emulator, the disc** (`--check-picker`). SPACE is pressed after each set
  of pips in turn. Each set cuts its own tick, the player starts on the tick
  chosen, and every trip matches again, in both tunes.
- **The optimiser** reproduces `data/<tune>/bytes.npy` exactly.
- **The real machine.** Each recording's envelope follows the model.

## Quality figures

`optimise.py score`: the power of the Amiga 500 reference over the power of
the model's departure from it, frame by frame, in dB.

**Lost Patrol**

| | Whole tune | 0 to 10 s | 40 to 70 s |
|---|---|---|---|
| Shipped bytes, weighted | 10.23 | 4.94 | 10.41 |
| Shipped bytes, flat 300 to 6000 Hz | 11.26 | 6.40 | 11.23 |
| Bytes as computed, weighted | 9.95 | 4.70 | 9.98 |
| Bytes as computed, flat | 11.17 | 6.30 | 11.08 |

**Woodland**

| | Whole tune | 0 to 10 s | 40 to 70 s |
|---|---|---|---|
| Shipped bytes, weighted | 8.76 | 7.76 | 8.60 |
| Shipped bytes, flat 300 to 6000 Hz | 9.97 | 9.35 | 9.92 |
| Bytes as computed, weighted | 8.59 | 7.55 | 8.40 |
| Bytes as computed, flat | 9.96 | 9.41 | 9.90 |

The reference follows the player's own positions and plays the events the
player was sent, so these figures cannot see a wrong pitch, a late note, a
dropped one or a rounded volume; the build prints pitch and the record counts
separately. They see nothing above half the mix rate. The weighting rests on
one recording of one Electron from one microphone position.

## What each build gives up

Both mixers read the nearest stored sample, with no interpolation, and both
level tables clip.

| | Lost Patrol | Woodland |
|---|---|---|
| Frames at level 0, at level 14 | 1.11%, 1.22% | 0.40%, 0.38% |
| Longest run of held frames | 21 (1.3 ms) | 40 (2.6 ms) |

**Lost Patrol**

- The tune plays once: the last stream bank is not chained back to the first.
  The player then runs off the stream with the carrier uncut, which is
  silence.
- Volumes 55, 39 and 23 are played as 56, 40 and 24 to save tables.
- Eight changes of volume reach a note on a voice with no table and are not
  made. No note is muted.
- The kick and the pad's fade-in copy keep their bytes as computed.

**Woodland**

- Channel 0's notes play at their samples' own volumes: its 355 changes of
  volume are ignored.
- Volumes on the other channels are whole eighths of the sample's own up to
  8 and quarters above, to 18 eighths: 1,649 are rounded. None is above the
  loudest.
- A slide's volumes are sent on every second tick, a cut at once: of 2,644
  changes of volume on channels 1 to 3, 1,190 are sent.
- 21 notes of channel 1 are not played. They double channel 0's lead at
  volume 6 of 29.
- 25 notes in each pass are cut short at nine block entries.
- Samples are stored at as little as 0.48 of the MOD's rate, and 3,752 bytes
  of tails are cut.

## Building

    python3 tools/lpt3.py --tune woodland                 # electron-woodland.ssd
    python3 tools/lpt3.py --tune woodland --no-install    # ... left in build/lpt3/ only
    python3 tools/lpt3.py --check-picker         # ... in the emulator, SPACE after each set of pips
    python3 tools/lpt3.py --no-picker --check    # no pips; every trip against the model
    python3 tools/lpt3.py --rows 40 --no-picker --check    # the first 40 rows: a quick test
    python3 tools/lpt3.py --wav                  # the model's output: previews/<tune>.wav
    python3 tools/lpt3.py --listing 7            # each frame with cycle counts
    python3 tools/lpt3.py --variants             # every variant, one line each

Without `--tune` the tune is `$TUNE`, else `lost-patrol`. Each disc rebuilds
byte for byte. Only the first command writes it in the root; every build
leaves its disc in `build/lpt3/`. A passing check prints `RESULT: every trip
matches the model`, or `RESULT: each choice starts the player on its tick and
every trip matches the model`.

Needs Python 3 with numpy, scipy and numba, and
[beebasm](https://github.com/stardot/beebasm). The checks also need the
emulator in `clkh/` (see its README) and the Electron's MOS, BASIC and a DFS
ROM. `build.sh` builds the emulator first if it is missing and `$CLK_ROOT`
names a Clock Signal tree.

Paths come from the environment: `BEEBASM` (default
`~/elite-electron-tools/beebasm`), `CLKH` (`clkh/build/clkh`) and `ELK_ROMS`
(`~/elite-electron-roms`).

### Regenerating the data by hand

`build.sh` runs all of this but the frame search. The steps, for the tune in
`$TUNE`:

    python3 tools/framesearch.py                 # data/frames: the two frames
    python3 tools/lpt3.py --pmap build/pitch.json    # one pass of the pitch map
    python3 tools/used.py --whole --check        # Lost Patrol: the kept lengths
    python3 tools/optimise.py log                # the read log and the reference
    python3 tools/optimise.py run                # build/optimise/<tune>/cur.npy
    python3 tools/optimise.py score build/optimise/<tune>/cur.npy
    python3 tools/optimise.py ship               # -> data/<tune>/bytes.npy
    python3 tools/lpt3.py --no-picker --check    # the trim: build/lpt3/trim-<tune>.json

A change to the compiler, the frames, a stored rate or the tune moves the
held frames, and the pitch map and the bytes with them. The build refuses
bytes made for another layout of the samples. `tools/tune.py` shows whether
another stored rate would tune Lost Patrol better.

## Layout

    electron-lost-patrol.ssd, electron-woodland.ssd    the discs
    build.sh, build-lost-patrol.sh, build-woodland.sh  rebuild a disc and compare it
    tools/tunes.py         what differs between the tunes; which one is being built
    tools/lpt3.py          generates the player's 6502, builds the disc, runs the checks
    tools/compiler.py      the song as event records, by an exact model of the player
    tools/common.py        constants, byte scaling, the start code and pips, the disc, the emulator run
    tools/song.py          the MOD's samples prepared, and its events
    tools/optimise.py      chooses the stored bytes against the Amiga 500 reference
    tools/framesearch.py   the search for the two 128-cycle frames
    tools/tune.py, used.py     which stored rates tune best; how much of each sample is read
    tools/modfile.py, ssd.py   read the MOD; write the disc image
    src/                   the loader and the display sync
    data/<tune>/           the tune's pitch map, stored bytes and trim
    data/frames/, data/response.json    the two frames; the Electron's response (from a recording of an earlier build)
    recordings/            both discs playing on a real Electron
    docs/, clkh/, mods/    the illustrated account, the headless emulator, the tunes

## Credits

**The music.** The theme from *Lost Patrol* (Ocean, 1990) is by Chris
Glaister; the rights are his and Ocean's successors'. *Woodland* is world 1
of *Superfrog* (Team17, 1993), music by Allister Brimble; the rights are
theirs. The MODs are included so that the discs can be rebuilt.

**Chris Evans (scarybeasts).** The project began as a port of his BBC Micro
sample player, described in the Stardot thread
"[New music: Lost Patrol, Supercars, Batman, Castle Master](https://stardot.org.uk/forums/viewtopic.php?t=34013)".
Taken from him: a stock Acorn machine playing a four-channel MOD from a
cycle-counted loop, the choice of Lost Patrol, and the emulator as ground
truth for every write. His code and his two central techniques are absent: he
builds his levels from the SN76489's three tone channels and holds sample
positions in VIA timers, and the Electron has neither chip. The cut carrier
is this project's own.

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

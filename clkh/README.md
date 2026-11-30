# clkh: a headless Acorn Electron

clkh runs an Acorn Electron (MOS 1.00) with a Plus 3 and sideways RAM in
every free ROM slot, on the emulation core of Thomas Harte's
[Clock Signal](https://github.com/TomHarte/CLK) (CLK), with no window and no
sound device. The emulator checks of `tools/lpt3.py` boot the disc on it and
read back every write to the ULA's sound registers, with the 2 MHz cycle each
landed on.

This is a copy of a harness written for another project, with two additions
for this one, both part of its model of the ElkSD128 (`ELKSDLAYOUT`):

- the board's lock register: a write to `&FC82` with bit 7 set unlocks the
  bottom 13.5K of bank 7 (where the board keeps MMFS), and with bit 7 clear
  locks it again;
- `ELKSDDFS7`: the filing system's ROM goes in slot 7, where the ElkSD128 has
  its own, so that slots 0 to 6 are all plain sideways RAM, as on the board.

The player uses seven banks and does not touch `&FC82`; the register is there
because an earlier experiment used the eighth bank.

## Building

    cmake -S clkh -B clkh/build -DCLK_ROOT=/path/to/clk
    make -C clkh/build -j6

`CLK_ROOT` is a Clock Signal tree with the headless Electron's capture and
bus hooks: branch `elk-headless` of
[ebenupton/CLK](https://github.com/ebenupton/CLK/tree/elk-headless), a fork
of Clock Signal. The tree is only read: CLK's Electron machine is compiled
from this folder's copy, `Electron.cpp`, whose changes are marked `clkh:`.
Clock Signal, and so `Electron.cpp`, is Thomas Harte's, under the MIT
licence: `LICENCE-CLK`.

The tools look for the binary at `clkh/build/clkh`, or `$CLKH`.

ROMs: `--rompath DIR` holding `os.rom`, `basic.rom` and `DFS-1770-2.20.rom`
(the tools pass `$ELK_ROMS`, by default `~/elite-electron-roms`). None of
them is in this repository.

`--soundlog F` writes every write to `&FE06` and `&FE07` to F, a line each:
the 2 MHz cycle, the register (6 or 7) and the value in hex.

The ElkSD128 is modelled by environment variables: `ELKSDLAYOUT` puts its
slots in (ROMs in 12, 14 and 15, nothing in 13, bank 7 with its bottom 13.5K
locked, sideways RAM in 0 to 6); `ELKSDDFS7` is described above; `ELKSD136`
pages as its firmware 136 does (a write to `&FE05` with any of bits 4 to 7
set pages nothing); `SWFILL=N` or `SWFILL=rand[:SEED]` fills the writable
sideways RAM before the boot, as a real machine's banks hold what was there
before. The tools set `ELKSDLAYOUT`, `ELKSDDFS7` and `SWFILL=rand:7`.

## Use

    clkh --rompath DIR [--media X.ssd] [--hostdisc X.ssd] [--oldrow] [--soundlog F] CMD...

The commands are listed at the top of `main.cpp`: `boot SECS`, `cycles N`,
`type TEXT`, `key NAME down|up`, `peek`, `poke`, `dump PREFIX` (the last
field as a 1024x313 PPM, 1/16 us a pixel), `regs`, the profiling commands
(`ramacc`, `prof`, `pclog` ...), and `serve CMDFIFO REPFIFO`, the harness's
mode (below). A disc that CLK's analyser gives to the BBC Micro is served by
the Plus 3's DFS all the same.

    clkh --rompath ~/elite-electron-roms --media disc.ssd boot 4 type '*CAT\n' boot 3 dump /tmp/x

## The serve mode

Not used by this repository; it is the other project's interface, and is
described because the code is here.

`clkh ... serve CMD REP` takes commands, one a line, from the named FIFO
`CMD`, and answers on `REP`, each answer a 4-byte little-endian length and
its bytes. Commands that answer nothing are not acknowledged (a client
sends them in batches ahead of one that answers).
Numbers are decimal or `0x` hex.

| Command | Answer | What |
|---|---|---|
| `run N` | an event | run at most N more 2 MHz cycles |
| `b ID PC MASK SIG` | | a breakpoint: stops at the opcode fetch of PC (in `&8000-&BFFF`, only with a slot in the bit mask MASK paged), if the bytes there begin with SIG (hex, or `-`) |
| `bd ID PC`, `bc` | | delete one; all |
| `r` | an event (`R`) | the registers |
| `ra V` `rx V` `ry V` `rs V` `rp V` | | set A, X, Y, S, P |
| `m SLOT A N` | N bytes | read: SLOT -1 is the CPU's view (main RAM, the paged slot, the MOS), 0-15 a slot |
| `w SLOT A HEX` | | write |
| `k CODE 0/1`, `kn NAME 0/1`, `kc` | | a key up or down (CLK's codes; `main.cpp`'s names); all up |
| `shiftbreak N` | | SHIFT+BREAK after N cycles (the disc's !Boot) |
| `cyc`, `fields` | text | the cycles run; the fields completed |
| `watch A...` | | count writes to these addresses (an event's watchgen) |
| `shot`, `dump PREFIX` | a PNG; `ok` | the last complete field: 640 x 256 (the display's 40 us by 256 lines); `main.cpp`'s raw dump |
| `treg A N` | | a compared region (in order) |
| `tgame 0/1`, `tstart 0/1`, `titer N`, `tprog K` | | the game entered (S%), started (TT170), the iteration, the program (page 1's figures) |
| `tdfs LO HI`, `tov LO HI SLOT`, `tstash LO HI` | | dfsin/dfsout's code; the overlay loader's code; its stash |
| `snap 0/1` | bytes | (1: settle first) the regions' bytes, then the filing system's addresses among them (2 bytes each) |
| `tsettle`, `tclear`, `tdirty` | ; ; addresses | settle (zero the filing system's bytes above page 0, and forget them); forget them; list them |
| `twritten`, `twoff` | 4096 bytes; | the main RAM written since `tgame 1`, a bit an address; stop recording |
| `t0d`, `tpage1` | text | page `&0D` writes by game code (iteration, PC, address); page 1's figures |
| `labclear`, `labfile PATH` | | labels: lines `SLOT START END NAME` (hex; SLOT -1 main RAM, -2 the MOS) |
| `accon SCREENLO`, `accoff`, `accreset`, `acctot`, `accdump` | ; ; ; text; text | count main-RAM accesses and cycles by label (`accreset` zeroes the counts) |
| `acckinds`, `accaddr`, `accpc` | text | the same traffic by kind (a zero-page operand, a `(zp),Y` or `(zp,X)` pointer fetch, the stack by `JSR`/`RTS`, `PHA`/`PLA`, `PHP`/`PLP` or an interrupt, page 1 as data, other data below the screen, screen reads and writes, code fetched from main RAM, hardware at `&FC00-&FEFF`), in all and by label; by the address touched; by the instruction that touched it (slot, PC, accesses, cycles, opcode) |
| `rotag N`, `roget` | ; hex | (`romap.mjs`) tag each page written from now with N (0: none; 1 flight, 2 docked, or'd in); the tags, a byte a page: sixteen slots of 64 pages, then main RAM's 128 |
| `quit` | | |

An event is `B|E|R cycles pc slot a x y s p f4 watchgen ids`: `B` a
breakpoint (pc its address, ids the breakpoints that matched), `E` the
cycles spent, `R` an answer to `r`. At a `B`, the machine is stopped inside
its opcode hook, before the instruction runs: registers and memory set then
are what it sees, and the next `run` resumes it.

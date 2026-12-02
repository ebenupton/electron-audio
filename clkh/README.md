# clkh: a headless Acorn Electron

clkh runs an Acorn Electron (MOS 1.00) with a Plus 3 and sideways RAM in
every free ROM slot, on the emulation core of Thomas Harte's
[Clock Signal](https://github.com/TomHarte/CLK), with no window and no sound
device. The checks of `tools/lpt3.py` boot the disc on it and read back every
write to the ULA's sound registers with the 2 MHz cycle it landed on.

## Building

    cmake -S clkh -B clkh/build -DCLK_ROOT=/path/to/clk
    make -C clkh/build -j6

`CLK_ROOT` is a Clock Signal tree with the headless Electron's hooks: branch
`elk-headless` of
[ebenupton/CLK](https://github.com/ebenupton/CLK/tree/elk-headless). The
tree is only read. CLK's Electron machine is compiled from this folder's
copy, `Electron.cpp`, whose changes are marked `clkh:`. Clock Signal, and so
`Electron.cpp`, is Thomas Harte's, under the MIT licence: `LICENCE-CLK`.

The tools look for the binary at `clkh/build/clkh`, or `$CLKH`.

## Use

    clkh --rompath DIR --media X.ssd [--shiftbreak N] [--soundlog F] CMD...

| | |
|---|---|
| `--rompath DIR` | holds `os.rom`, `basic.rom` and `DFS-1770-2.20.rom`; none is in this repository. The tools pass `$ELK_ROMS` |
| `--shiftbreak N` | SHIFT+BREAK after N cycles, so that the disc's `!BOOT` runs |
| `--soundlog F` | every write to `&FE06` and `&FE07`, a line each: the 2 MHz cycle, the register (6 or 7), the value in hex |
| `boot SECS` | run for SECS seconds of the machine's time |
| `key NAME down\|up` | press or release a key |

The ElkSD128 is modelled through the environment. The tools set all three.

| | |
|---|---|
| `ELKSDLAYOUT` | the board's slots: ROMs in 12, 14 and 15, nothing in 13, bank 7 with its bottom 13.5K locked, sideways RAM in 0 to 6 |
| `ELKSDDFS7` | the filing system's ROM in slot 7, where the board has its own, so that slots 0 to 6 are plain RAM |
| `SWFILL=rand:SEED` | the sideways RAM filled with noise before the boot, as a real machine's banks hold what was there before (`SWFILL=N`: with byte N) |

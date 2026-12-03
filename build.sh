#!/bin/bash
# Builds one tune's disc from its MOD and proves it is the committed one.
#
#   ./build.sh lost-patrol|woodland            the whole pipeline: regenerate the tune's data in build/regen/<tune>
#                                              (the pitch map by its passes where the tune has them, the optimiser's
#                                              bytes, the trim), build the disc from them, run both emulator checks,
#                                              and compare the disc and every regenerated file with the committed ones
#   ./build.sh lost-patrol|woodland --quick    build the disc from the committed data and compare it
#
# Two things are inputs and are checked, where the rest is made again (tools/tunes.py).  Lost Patrol's pitch map is
# copied from data/lost-patrol: its passes do not settle.  Lost Patrol's kept sample lengths are configuration, and
# used.py --whole --check fails if the tune reads past one.  build-lost-patrol.sh and build-woodland.sh run this
# file for their tunes and pass --quick on.
#
# Needs python3 (numpy, scipy, numba), beebasm ($BEEBASM), the Electron's ROMs ($ELK_ROMS) and, for the checks, the
# emulator clkh/build/clkh ($CLKH); if that is not built and $CLK_ROOT names a Clock Signal tree, it is built first.
# Exits non-zero at the first failure or difference.
set -eo pipefail
cd "$(dirname "$0")"
T=$1
[ -n "$T" ] || { echo "usage: ./build.sh lost-patrol|woodland [--quick]"; exit 2; }
export TUNE=$T
DISC=$(python3 -c "import sys; sys.path.insert(0, 'tools'); import tunes; print(tunes.CFG['disc'])")
PASSES=$(python3 -c "import sys; sys.path.insert(0, 'tools'); import tunes; print(tunes.CFG['passes'] or 0)")
PREP=$(python3 -c "import sys; sys.path.insert(0, 'tools'); import tunes; print(tunes.CFG['prep'])")
step() { echo; echo "== $T: $*"; }

if [ "$2" = "--quick" ]; then
    step "the disc from the committed data"
    python3 tools/lpt3.py --no-install
    cmp build/lpt3/lpt3.ssd "$DISC"
    echo "PASS: $DISC is the disc the committed data builds"
    exit 0
fi

if [ ! -x "${CLKH:-clkh/build/clkh}" ]; then
    [ -n "$CLK_ROOT" ] || { echo "no emulator: build clkh (clkh/README.md), or set CLKH, or set CLK_ROOT and run again"; exit 2; }
    step "the emulator"
    cmake -S clkh -B clkh/build -DCLK_ROOT="$CLK_ROOT" > /dev/null
    make -C clkh/build -j6 > /dev/null
fi

REGEN=build/regen/$T
rm -rf "$REGEN" build/optimise/"$T" build/lpt3/trim-"$T".json
mkdir -p "$REGEN"
export TUNEDATA="$PWD/$REGEN"

if [ "$PASSES" -gt 0 ]; then
    step "the pitch map: $PASSES passes from nothing"
    i=0
    while [ $i -lt "$PASSES" ]; do
        python3 tools/lpt3.py --pmap "$REGEN/pitch.json" | grep "tonal notes"
        i=$((i + 1))
    done
else
    step "the pitch map: given"
    cp data/"$T"/pitch.json "$REGEN"/pitch.json
fi
if [ "$PREP" = "fixed" ]; then
    step "the lengths kept"
    python3 tools/used.py --whole --check | tail -1
fi
step "the bytes: the optimiser"
python3 tools/optimise.py log
python3 tools/optimise.py run | tail -4
python3 tools/optimise.py ship
step "the trim, and every trip against the model"
python3 tools/lpt3.py --no-picker --check | tee build/check-"$T".txt | grep -E "trim|clkh|second pass|RESULT"
grep -q "RESULT: every trip matches the model" build/check-"$T".txt
cp build/lpt3/trim-"$T".json "$REGEN"/trim.json
step "the disc, SPACE after each set of pips"
python3 tools/lpt3.py --check-picker --no-install | tee build/check-picker-"$T".txt | grep -E "SPACE|RESULT"
grep -q "RESULT: each choice starts the player on its tick and every trip matches the model" build/check-picker-"$T".txt
step "against the committed files"
cmp build/lpt3/lpt3.ssd "$DISC"
for f in "$REGEN"/*; do
    cmp "$f" data/"$T"/"$(basename "$f")"
done
[ "$(ls "$REGEN" | wc -l)" -eq "$(ls data/"$T" | wc -l)" ]
echo "PASS: $DISC and data/$T ($(ls "$REGEN" | tr '\n' ' ')) are what the pipeline makes from $(python3 -c "import sys; sys.path.insert(0, 'tools'); import tunes; print(tunes.CFG['mod'])")"

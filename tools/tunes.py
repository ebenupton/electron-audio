"""The tunes: what differs between them, and which one is being built.

The tune is named by --tune on a tool's command line, or by the environment
variable TUNE; with neither it is DEFAULT.  A tune's own data (the pitch map,
the trim, the chosen bytes) is in data/<tune>/.

  mod, disc, preview   the MOD, the disc's name, the seconds of the model's
                       output that --wav writes (None: all of it)
  prep                 how the samples are prepared (song.py): "fixed", at
                       rates and lengths given here; "auto", at rates set by
                       each sample's highest note, with the tails trimmed
  frames               the frames the player has: "A" the ordinary frame, "B"
                       the drum frame
  blocks               the stream stored once for each pattern and played
                       through an order (compiler.py); else one linear stream
  passes               the passes of lpt3.py --pmap that make the pitch map
                       from nothing (build.sh); None: the map in data/<tune>/
                       is an input
  the rest             see where each is read
"""
import os, sys

TUNES = {
    "lost-patrol": dict(
        title="Lost Patrol", disctitle="LPT2", mod="mods/lost patrol (theme).mod", disc="electron-lost-patrol.ssd", preview=(30.0, 75.0),
        prep="fixed", frames=("A", "B"), blocks=False, gain=3.0,
        drums=(2, 4, 5),                    # the samples stored at the mix rate
        banksmp=(1, 2),                     # channel 0's samples: in the mixer's bank
        mainsmp=(3, 6, 4, 5, 2),            # the others, in the order they lie in main RAM
        native={3: 59},                     # the volume a sample is stored at (else 64)
        rho={1: 0.9815, 6: 1.0315},         # stored samples per original sample, for the tonal samples
        looplen={3: 6508},                  # the pad's stored loop, bytes
        keep={6: 4148, 5: 2540, 4: 2539},   # the bytes of these one-shots that are stored: the tune reads no further (used.py --check)
        tail=1200,                          # frames of a loop's start kept after its end
        volmerge={55: 56, 39: 40, 23: 24},  # volumes played as their neighbours: fewer volume tables
        hp=450.0, hp_of={1: 300.0},         # the high-pass, Hz at a sample's median pitch; the bass sample's
        rowframes=2500,                     # frames between the compiler's rows: here a row of the tune
        pitch=1.0092,                       # the step correction for a note the pitch map does not have: the tune's average
        mute=(40, 20),                      # a tonal note, a drum, that cannot have a table is played as stored if its volume is at least this, else not at all
        # the pad's chords need three notes at reduced volume, and the ordinary frame has two tables.  Two more
        # copies of the pad, with the volumes in the bytes, are played on the plain voice: its attack and first row
        # at volume a, then one turn of its loop at v, stored at r of the pad's rate; and a fade-in (these volumes
        # row by row, at period fadep) from its second row on, at fader of the pad's rate
        copies=dict(s=3, a=32, v=48, r=0.45439, fade=[0, 7, 16, 24, 32, 40, 48, 56], fadep=381, fader=0.43749),
        short_wait=False,                   # the one-byte record for a wait of 255 frames
        table_bytes=False,                  # a change of volume table sends only the address bytes that change
        frozen=(4,),                        # samples the optimiser leaves as computed: the kick
        passes=None),                       # the pitch map is given (data/lost-patrol/pitch.json): its passes go round a cycle of two and do not come to it
    "woodland": dict(
        title="Woodland", disctitle="WOODLAND", mod="mods/woodland.mod", disc="electron-woodland.ssd", preview=None,
        prep="auto", frames=("A",), blocks=True, gain=3.0,
        drums=(),
        bankch=0,                           # the channel played by the mixer-bank voice, which has no volume table: the one whose volume changes least
        bankpri=(4, 5, 6, 3, 1),            # the bank's samples, most notes first: the last are stored at a lower rate until all fit
        hicopy=(10, 8, 9),                  # main RAM's spare bytes: a second copy of these, in this order, at twice the rate, for the low notes
        drop=((1, 4),),                     # (channel, sample): notes not played (channel 1's sample 4 doubles channel 0's lead at volume 6 of 29)
        tailrms_bank=1.2,                   # the tail trim's threshold for the bank's copies (main RAM's: 1)
        bankcap=12288, maincap=31900,       # room for samples in the mixer's bank and in main RAM (the compiler asserts)
        rowframes=312.5,                    # frames between the compiler's rows: here a tick of the tune, a 50th of a second
        pitch=1.0092,
        mute=(0, 0),
        copies=None,
        short_wait=True,
        table_bytes=True,
        frozen=(),
        passes=4),                          # passes of the pitch map, from nothing
}
DEFAULT = "lost-patrol"


def _name():
    for i, a in enumerate(sys.argv):
        if a == "--tune" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if a.startswith("--tune="):
            return a[7:]
    return os.environ.get("TUNE", DEFAULT)


TUNE = _name()
if TUNE not in TUNES:
    sys.exit("no tune %r: one of %s" % (TUNE, ", ".join(TUNES)))
CFG = TUNES[TUNE]


def argument(ap):
    """The --tune argument, for a tool's --help (it is read here, before the tool's own arguments)."""
    ap.add_argument("--tune", default=TUNE, choices=list(TUNES), help="the tune (default: $TUNE, else %s)" % DEFAULT)

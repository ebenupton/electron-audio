"""The weighting of the model's scores and of the optimiser's error: the
Electron's speaker as it was measured (through a microphone, from test discs
and from the hiss of an early recording) and the ear's A-weighting."""
import numpy as np


def aweight_db(f):
    f = np.maximum(f, 1.0)
    ra = (12194.0 ** 2 * f ** 4) / ((f ** 2 + 20.6 ** 2) * np.sqrt((f ** 2 + 107.7 ** 2) * (f ** 2 + 737.9 ** 2)) * (f ** 2 + 12194.0 ** 2))
    return 20 * np.log10(ra) + 2.0


# The speaker, dB against 500 Hz.  Up to 6 kHz from a test disc's steady tones; above, from the hiss of a
# recording of an earlier one-bit player (its modulator's known noise as the probe), anchored at 5-6 kHz;
# 15-18 kHz assumed (the room has a 15.6 kHz line there).
RESP2 = [(450, 0.0), (800, -2.5), (1250, -4.6), (1750, -3.9), (2250, -2.0), (2750, -0.3), (3250, 4.5), (3750, 7.8),
         (4500, -1.6), (5500, -7.1), (6500, -14.4), (7500, -11.9), (9000, -20.4), (11000, -22.4), (13500, -23.2),
         (16500, -30.0), (20000, -51.0), (26000, -60.0), (31250, -65.0)]


def speaker_db2(f):
    ff, vv = zip(*RESP2)
    d = np.interp(f, ff, vv)
    # below 300 Hz: a small speaker's roll-off (2nd order at ~300 Hz)
    return np.where(f < 450, d + 40 * np.log10(np.maximum(f, 20) / 450) * (f < 450), d)


def weight2(f):
    return 10 ** ((speaker_db2(f) + aweight_db(f)) / 10)

"""The measure the model's scores are weighted by: the Electron's speaker as
it was measured (through a microphone, from test discs and from the hiss of
an early recording) and the ear's A-weighting, at the ULA's 62.5 kHz tick
rate."""
import numpy as np

FS = 62500.0


def aweight_db(f):
    f = np.maximum(f, 1.0)
    ra = (12194.0 ** 2 * f ** 4) / ((f ** 2 + 20.6 ** 2) * np.sqrt((f ** 2 + 107.7 ** 2) * (f ** 2 + 737.9 ** 2)) * (f ** 2 + 12194.0 ** 2))
    return 20 * np.log10(ra) + 2.0


# dB re 500 Hz.  Up to 6 kHz from SDMTEST's lines; above, from the hiss of the
# first SDMLP recording (the modulator's known noise as the probe), anchored
# at 5-6 kHz; 15-18 kHz assumed (the room has a 15.6 kHz line there).
RESP2 = [(450, 0.0), (800, -2.5), (1250, -4.6), (1750, -3.9), (2250, -2.0), (2750, -0.3), (3250, 4.5), (3750, 7.8),
         (4500, -1.6), (5500, -7.1), (6500, -14.4), (7500, -11.9), (9000, -20.4), (11000, -22.4), (13500, -23.2),
         (16500, -30.0), (20000, -51.0), (26000, -60.0), (31250, -65.0)]


def speaker_db2(f, lo_db=-20.0):
    ff, vv = zip(*RESP2)
    d = np.interp(f, ff, vv)
    # below 300 Hz: a small speaker's roll-off (2nd order at ~300 Hz)
    return np.where(f < 450, d + 40 * np.log10(np.maximum(f, 20) / 450) * (f < 450), d)


def weight2(f):
    return 10 ** ((speaker_db2(f) + aweight_db(f)) / 10)


def wsnr2(y, x, lo=50):
    Y = np.fft.rfft(y - y.mean())
    X = np.fft.rfft(x - x.mean())
    f = np.fft.rfftfreq(len(y), 1 / FS)
    W = weight2(f) * (f > lo)
    return 10 * np.log10(np.sum(W * np.abs(X) ** 2) / np.sum(W * np.abs(Y - X) ** 2))


def snr(y, x, lo=100, hi=4000):
    Y = np.fft.rfft(y - y.mean())
    X = np.fft.rfft(x - x.mean())
    f = np.fft.rfftfreq(len(y), 1 / FS)
    m = (f > lo) & (f < hi)
    return 10 * np.log10(np.sum(np.abs(X[m]) ** 2) / np.sum(np.abs(Y[m] - X[m]) ** 2))

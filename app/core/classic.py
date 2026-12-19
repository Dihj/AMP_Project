"""Vectorized classic daily Canadian FWI, checked against cffdrs 1.10.0.

Van Wagner & Pickett (1985) daily equations, with the latitude tables,
humidity ceiling and reversible FFMC scale of the pinned CFS reference.
All arguments at this boundary are float64. Wind is km/h and rain is mm.
"""

import numpy as np

REFERENCE = "4d20a303bf94febccce62f068cc8ffad0fec57c1"
SCALE = 250 * 59.5 / 101
# Rows are ordered south to north. Month columns start in January.
DAY_LENGTH = np.array(
    [
        [11.5, 10.5, 9.2, 7.9, 6.8, 6.2, 6.5, 7.4, 8.7, 10, 11.2, 11.8],
        [10.1, 9.6, 9.1, 8.5, 8.1, 7.8, 7.9, 8.3, 8.9, 9.4, 9.9, 10.2],
        [9] * 12,
        [7.9, 8.4, 8.9, 9.5, 9.9, 10.2, 10.1, 9.7, 9.1, 8.6, 8.1, 7.8],
        [6.5, 7.5, 9, 12.8, 13.9, 13.9, 12.4, 10.9, 9.4, 8, 7, 6],
    ]
)
DRYING = np.array(
    [
        [6.4, 5, 2.4, 0.4, -1.6, -1.6, -1.6, -1.6, -1.6, 0.9, 3.8, 5.8],
        [1.4] * 12,
        [-1.6, -1.6, -1.6, 0.9, 3.8, 5.8, 6.4, 5, 2.4, 0.4, -1.6, -1.6],
    ]
)


def fine_fuel(code, t, h, wind, rain):
    moisture = SCALE * (101 - code) / (59.5 + code)
    through = np.maximum(rain - 0.5, 0)
    with np.errstate(divide="ignore"):
        gain = (
            42.5
            * through
            * np.exp(-100 / (251 - moisture))
            * (1 - np.exp(-6.93 / through))
        )
    gain += 0.0015 * np.maximum(moisture - 150, 0) ** 2 * np.sqrt(through)
    wet = np.minimum(moisture + gain, 250)
    heat = 0.18 * (21.1 - t) * (1 - np.exp(-0.115 * h))
    vapour = np.exp((h - 100) / 10)
    dry_eq = 0.942 * h**0.679 + 11 * vapour + heat
    wet_eq = 0.618 * h**0.753 + 10 * vapour + heat
    drying = wet > dry_eq
    equilibrium = np.where(drying, dry_eq, np.maximum(wet, wet_eq))
    fraction = np.where(drying, h, 100 - h) / 100
    rate = 0.424 * (1 - fraction**1.7) + 0.0694 * np.sqrt(wind) * (1 - fraction**8)
    decay = 10 ** (rate * 0.581 * np.exp(0.0365 * t))
    final = equilibrium + (wet - equilibrium) / decay
    return np.clip(59.5 * (250 - final) / (SCALE + final), 0, 101)


def duff(code, t, h, rain, length):
    effective = np.maximum(0.92 * rain - 1.27, 0)
    log_code = np.log(np.maximum(code, 1))
    resistance = np.select(
        [code <= 33, code <= 65],
        [100 / (0.5 + 0.3 * code), 14 - 1.3 * log_code],
        default=6.2 * log_code - 17.2,
    )
    wet = (
        20
        + 280 / np.exp(0.023 * code)
        + 1000 * effective / (48.77 + resistance * effective)
    )
    after = np.where(rain > 1.5, 43.43 * (5.6348 - np.log(wet - 20)), code)
    return (
        np.maximum(after, 0)
        + 1.894 * np.maximum(t + 1.1, 0) * (100 - h) * length * 1e-4
    )


def drought(code, t, rain, factor):
    effective = np.where(rain > 2.8, 0.83 * rain - 1.27, 0)
    after = code - 400 * np.log(1 + 3.937 * effective / (800 * np.exp(-code / 400)))
    return (
        np.maximum(after, 0) + np.maximum(0, 0.36 * np.maximum(t + 2.8, 0) + factor) / 2
    )


def danger(ffmc, dmc, dc, wind):
    fuel = SCALE * (101 - ffmc) / (59.5 + ffmc)
    isi = (
        0.208
        * np.exp(0.05039 * wind)
        * 91.9
        * np.exp(-0.1386 * fuel)
        * (1 + fuel**5.31 / 49300000)
    )
    total = dmc + 0.4 * dc
    base = np.divide(0.8 * dmc * dc, total, out=np.zeros_like(total), where=total > 0)
    excess = np.divide(dmc - base, dmc, out=np.zeros_like(dmc), where=dmc > 0)
    correction = excess * (0.92 + (0.0114 * dmc) ** 1.7)
    bui = np.where(base >= dmc, base, np.maximum(dmc - correction, 0))
    intensity = (
        0.1
        * isi
        * np.where(
            bui <= 80,
            0.626 * bui**0.809 + 2,
            1000 / (25 + 108.64 / np.exp(0.023 * bui)),
        )
    )
    fwi = np.where(
        intensity <= 1,
        intensity,
        np.exp(2.72 * (0.434 * np.log(np.maximum(intensity, 1))) ** 0.647),
    )
    return isi, bui, fwi


def daily(seed, weather, lat, months):
    ffmc, dmc, dc = seed
    lengths = DAY_LENGTH[np.searchsorted([-30, -10, 10, 30], lat, side="left")]
    factors = DRYING[np.searchsorted([-20, 20], lat, side="left")]
    output = np.empty((6, len(months), *ffmc.shape))
    with np.errstate(invalid="ignore", over="ignore", divide="ignore"):
        for i, month in enumerate(months):
            t, h, wind, rain = (values[i] for values in weather)
            h = np.where(h >= 100, 99.9999, h)
            ffmc = fine_fuel(ffmc, t, h, wind, rain)
            dmc = duff(dmc, t, h, rain, lengths[:, month - 1, None])
            dc = drought(dc, t, rain, factors[:, month - 1, None])
            output[:, i] = (ffmc, dmc, dc, *danger(ffmc, dmc, dc, wind))
    return output

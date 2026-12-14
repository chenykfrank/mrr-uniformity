"""Bounded, illuminated, two-sided I-V check. No search for breakdown or ratings."""

import csv
import time
from statistics import mean, stdev

from .drivers import require

LIMIT_A = 10e-6
REVERSE_V = 0.2


def infer(pairs, noise):
    """Require two successive nonlinear rectifying pairs with the same sign."""
    if len(pairs) < 3:
        return 0
    floor = max(1e-9, 8 * noise)
    signs = []
    for before, now in zip(pairs[-3:-1], pairs[-2:]):
        pos, neg = now
        if min(pos, neg) < -floor:
            return 0
        k = 0 if pos > neg else 1
        if now[k] < 5 * max(floor, now[1-k]) or now[k] < 1.6 * max(floor, before[k]):
            return 0
        signs.append(1 if k == 0 else -1)
    return signs[0] if signs[0] == signs[1] else 0


def characterize(smu, folder, settle):
    """Return a tentative bias direction. Inconclusive I-V means use 0 V."""
    pairs, all_values, zeros, deviations = [], [], [], []
    with (folder / "iv.csv").open("x", newline="", buffering=1) as f:
        writer = csv.writer(f)
        writer.writerow(["bias_set_V", "mean_A", "sd_A", "limit_A", "i1_A", "i2_A", "i3_A"])

        def sample(v):
            smu.level(v, LIMIT_A)
            time.sleep(settle)
            vals = [smu.current(LIMIT_A) for _ in range(3)]
            all_values.extend(vals)
            deviations.append(stdev(vals))
            writer.writerow([v, mean(vals), deviations[-1], LIMIT_A, *vals])
            return mean(vals)

        zeros.append(sample(0))
        if abs(zeros[-1]) >= 0.5*LIMIT_A:
            return dict(forward_sign=None, selected_V=0.0, baseline_A=zeros[0],
                        max_observed_abs_A=max(map(abs, all_values)), max_tested_abs_V=0.0,
                        limit_A=LIMIT_A, illumination="on", decision="high_baseline_zero_bias")
        sign = 0
        for i in range(1, 11):
            v = i / 20
            readings = {}
            for direction in ((1, -1) if i % 2 else (-1, 1)):
                readings[direction] = sample(direction*v)
                zeros.append(sample(0))
            baseline = mean(zeros[-3:])
            pairs.append((readings[1] - baseline, baseline - readings[-1]))
            sign = infer(pairs, max(max(deviations), max(zeros)-min(zeros)))
            if (sign and v >= REVERSE_V) or max(abs(n) for n in all_values) >= 0.5*LIMIT_A:
                if v < REVERSE_V:
                    sign = 0
                break
    return dict(forward_sign=sign or None, selected_V=-sign*REVERSE_V if sign else 0.0,
                baseline_A=mean(zeros), max_observed_abs_A=max(map(abs, all_values)),
                max_tested_abs_V=v, limit_A=LIMIT_A, illumination="on",
                decision="tentative_reverse" if sign else "inconclusive_zero_bias")

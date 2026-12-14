"""Repeatability on one wavelength grid. All currents are stored in amperes."""

import csv
import math
from statistics import correlation, mean, median, stdev


def csv_file(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def crossing(x, y, i, direction, level):
    j = i
    while 0 <= j + direction < len(x):
        k = j + direction
        if y[k] <= level < y[j]:
            return x[j] + (x[k] - x[j]) * (level - y[j]) / (y[k] - y[j])
        j = k
    return None


def peak(x, currents, ref=None, match_nm=0.25):
    """Largest interior |I| peak on pass one. Track this resonance on later passes."""
    y = [abs(v) for v in currents]
    dx = x[1] - x[0]
    noise = median(abs(a - 2*b + c) for a, b, c in zip(y, y[1:], y[2:])) / 1.652
    floor = max(6 * noise, 1e-15)
    result = dict(status="no_resolved_peak", grid_peak_nm=None, center_nm=None, peak_A=None, baseline_abs_A=None,
                  amplitude_A=None, current_fwhm_nm=None)
    if ref is None and max(y[0], y[-1]) >= max(y):
        result["status"] = "edge_or_flat"
        return result
    candidates = [i for i in range(1, len(y) - 1)
                  if y[i-1] < y[i] >= y[i+1] and (ref is None or abs(x[i] - ref) <= match_nm)]
    if not candidates:
        return result
    i = max(candidates, key=y.__getitem__)
    # Use the higher of the two local valley floors. Avoid distant baseline drift.
    radius = max(4, round(1.0 / dx))
    base = max(min(y[max(0, i-radius):i+1]), min(y[i:i+radius+1]))
    amp = y[i] - base
    if amp <= floor:
        return result
    result.update(grid_peak_nm=x[i], peak_A=currents[i], baseline_abs_A=base, amplitude_A=amp)
    left = crossing(x, y, i, -1, base + amp / 2)
    right = crossing(x, y, i, 1, base + amp / 2)
    if left is None or right is None or right - left < 3 * dx:
        result["status"] = "under_sampled"
        return result
    if max(y[0], y[-1]) >= base + amp / 2 and (i < radius or i + radius >= len(y)):
        if (i < radius and y[0] >= base + amp / 2) or (
                i + radius >= len(y) and y[-1] >= base + amp / 2):
            result["status"] = "edge"
            return result
    a, b, c = y[i-1:i+2]
    center = x[i] + 0.5 * dx * (a - c) / (a - 2*b + c)
    if ref is not None and abs(center - ref) > match_nm:
        result["status"] = "outside_matching_window"
        return result
    result.update(status="ok", center_nm=center, current_fwhm_nm=right-left)
    return result


def analyze(folder, x, curves, simulated, match_nm):
    stats = [dict(wavelength_nm=nm, mean_A=mean(values), sd_A=stdev(values),
                  last_minus_first_A=values[-1]-values[0], span_A=max(values)-min(values))
             for nm, values in zip(x, zip(*curves))]
    csv_file(folder / "pointwise.csv", stats)
    first = peak(x, curves[0])
    rows = []
    scale = max(curves[0]) - min(curves[0])
    for idx, curve in enumerate(curves, 1):
        row = dict(first)
        if idx > 1:
            if first["status"] in ("ok", "under_sampled"):
                row = peak(x, curve, first["center_nm"] or first["grid_peak_nm"], match_nm)
            else:
                row["status"] = "no_reference"
        err = math.sqrt(mean((a-b)**2 for a, b in zip(curve, curves[0])))
        rho = correlation(curves[0], curve) if scale and max(curve) > min(curve) else None
        delta = None
        if row["status"] in ("ok", "under_sampled"):
            delta = round(1000*(row["grid_peak_nm"]-first["grid_peak_nm"]), 5)
        rows.append(dict(scan=idx, **row, grid_shift_pm=delta, pearson_vs_first=rho, rms_vs_first_A=err,
                         nrmse_vs_first=err / scale if scale > 0 else None))
    csv_file(folder / "scans.csv", rows)
    valid = [r for r in rows if r["status"] == "ok"]
    summary = dict(scans=len(rows), valid_peaks=len(valid), peak_sd_pm=None,
                   peak_span_pm=None, amplitude_cv_pct=None, mean_current_fwhm_nm=None,
                   current_fwhm_sd_pm=None, max_point_sd_A=max(r["sd_A"] for r in stats))
    summary.update(last_vs_first_nrmse=rows[-1]["nrmse_vs_first"],
                   last_vs_first_pearson=rows[-1]["pearson_vs_first"],
                   last_grid_shift_pm=rows[-1]["grid_shift_pm"])
    if len(valid) == len(rows):
        centers = [r["center_nm"] for r in valid]
        amps = [r["amplitude_A"] for r in valid]
        widths = [r["current_fwhm_nm"] for r in valid]
        summary.update(peak_sd_pm=1000*stdev(centers), peak_span_pm=1000*(max(centers)-min(centers)),
                       amplitude_cv_pct=100*stdev(amps)/mean(amps),
                       mean_current_fwhm_nm=mean(widths), current_fwhm_sd_pm=1000*stdev(widths))
    plot(folder / "overlay.svg", x, curves, stats, simulated)
    return summary


def plot(path, x, curves, stats, simulated):
    palette = ["#006c77", "#da662b", "#5454b9", "#ab3470", "#5b8737"]
    title = "SIMULATION · " if simulated else ""
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1100 640">',
           '<rect width="1100" height="640" fill="white"/>',
           '<g font-family="Arial, sans-serif" font-size="15" fill="#183247">',
           f'<text x="100" y="38" font-size="24">{title}Ring photocurrent · {len(curves)} scans</text>']
    for i in range(len(curves)):
        out.append(f'<text x="{108+i*91}" y="68" fill="{palette[i%5]}">━ Run {i+1}</text>')
    for top, height, sets, label in [
        (116, 252, [[v*1e6 for v in c] for c in curves], "Signed current (µA)"),
        (441, 107, [[r["sd_A"]*1e9 for r in stats]], "Pointwise sample SD (nA)")
    ]:
        lo, hi = min(map(min, sets)), max(map(max, sets))
        pad = max((hi - lo) * 0.06, 1e-9)
        lo, hi = lo - pad, hi + pad
        out.append(f'<text x="108" y="{top-12}">{label}</text>')
        for i in range(5):
            v = hi - (hi-lo)*i/4
            y = top + height*i/4
            out += [f'<path stroke="#dce5eb" d="M108 {y}h950"/>',
                    f'<text x="98" y="{y+5}" text-anchor="end">{v:.5g}</text>']
        for i, values in enumerate(sets):
            pts = " ".join(f"{108+950*j/(len(x)-1):.2f},{top+height*(hi-v)/(hi-lo):.2f}"
                           for j, v in enumerate(values))
            out.append(f'<polyline fill="none" stroke="{palette[i%5]}" stroke-width="1.7" points="{pts}"/>')
    for i in range(6):
        value = x[0] + (x[-1]-x[0])*i/5
        out.append(f'<text x="{108+i*190}" y="579" text-anchor="middle">{value:.4f}</text>')
    out.append('<text x="583" y="616" text-anchor="middle">Wavelength setpoint (nm)</text></g></svg>')
    path.write_text("\n".join(out), encoding="utf-8")

"""M6: optical failure study. Detection delay vs lead time on the ARNO optical datasets.

    make data-optical && uv run python analysis/optical_failure_study.py \
        > docs/results/m6-optical-failure.md

For each dataset, thresholds are learned on the normal-condition phases only (before the
first injected failure), then applied to the failure phase. Every number in the output is
computed by this script from the downloaded files.
"""

from __future__ import annotations

import itertools
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from infraguard.ml.optical import FIRST_AMP, RECEIVER, Outcome, episodes, load, score_alarms

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data/raw/optical-failure"

# Phase boundaries from the dataset README (unix seconds).
DATASETS = {
    "hard": {
        "file": "HardFailure_dataset.csv",
        "failure_phase": 1623423687,
        "about": "10 h: 6 h normal, 2 h random 0-18 dB attenuation changes every 10 s, then 2 h "
        "with an extra 25 dB step every 40 s that breaks the link for about 10 s",
    },
    "soft": {
        "file": "SoftFailure_dataset.csv",
        "failure_phase": 1624471536,
        "about": "8 h: 4 h of slow sinusoidal attenuation (about 0.5 dB a minute), then 4 h with an "
        "extra 10 dB step every 4 minutes; BER and OSNR degrade but the link stays up",
    },
}
Q = 0.001  # alarm outside the 0.1% / 99.9% quantiles of normal-phase samples
LOOKBACK_S = 60.0
MAX_DELAY_S = 30.0

DETECTORS = {
    # name: (device id, column, "low" or "high")
    "receiver OSNR low": (RECEIVER, "osnr", "low"),
    "receiver BER high": (RECEIVER, "ber", "high"),
    "first amplifier input power low": (FIRST_AMP, "input_power", "low"),
}


def fmt_s(values: list[float]) -> str:
    if not values:
        return "n/a"
    return f"{statistics.median(values):+.0f} s ({min(values):+.0f} to {max(values):+.0f})"


def study(name: str, cfg: dict[str, object], w: object) -> dict[str, Outcome]:
    write = w  # type: ignore[assignment]
    df = load(RAW / str(cfg["file"]))
    split = int(cfg["failure_phase"])  # type: ignore[call-overload]
    normal = df[df["ts"] < split]
    test = df[df["ts"] >= split]
    amp = test[test["id"] == FIRST_AMP]
    failures = episodes(amp["ts"], amp["failure"])
    durations = [ep.end - ep.start + 3.5 for ep in failures]
    gaps = [b.start - a.start for a, b in itertools.pairwise(failures)]
    flagged_normal = int(normal["failure"].sum())

    write(f"## {name.capitalize()} failures\n\n")
    write(f"{cfg['about']}.\n\n")
    write("| Measure | Value |\n|---|---:|\n")
    write(f"| Rows | {len(df):,} |\n")
    write(f"| Duration | {(df['ts'].max() - df['ts'].min()) / 3600:.2f} h |\n")
    interval = df[df["id"] == RECEIVER]["ts"].diff().median()
    write(f"| Median sample interval (receiver) | {interval:.1f} s |\n")
    write(f"| Normal-phase rows (thresholds learned here) | {len(normal):,} |\n")
    write(f"| Normal-phase rows flagged as failure | {flagged_normal} |\n")
    write(f"| Failure episodes in the failure phase (first amplifier) | {len(failures)} |\n")
    write(f"| Episode length, median | {statistics.median(durations):.1f} s |\n")
    write(f"| Time between episode starts, median | {statistics.median(gaps):.0f} s |\n\n")

    write("What the receiver sees (failure-phase samples):\n\n")
    write("| Metric at the receiver | Normal phase, median | Inside failures, median |\n")
    write("|---|---:|---:|\n")
    rx = test[test["id"] == RECEIVER]
    inside = pd.Series(False, index=rx.index)
    for ep in failures:
        inside |= (rx["ts"] >= ep.start) & (rx["ts"] <= ep.end)
    nrx = normal[normal["id"] == RECEIVER]
    for col, label in (("osnr", "OSNR (dB)"), ("ber", "BER")):
        write(f"| {label} | {nrx[col].median():.3g} | {rx.loc[inside, col].median():.3g} |\n")
    write("\n")

    results: dict[str, Outcome] = {}
    write(
        f"Alarms: a sample outside the {100 * Q:.1f}% / {100 * (1 - Q):.1f}% quantile of the normal "
        f"phase; consecutive alarm samples form one run. A run that starts up to {MAX_DELAY_S:.0f} s "
        "after a failure ends belongs to that failure (the receiver recovers later than the "
        f"label). An episode is detected by the first run starting between {LOOKBACK_S:.0f} s "
        f"before it (but after the previous failure's window) and {MAX_DELAY_S:.0f} s after its "
        "first flagged sample; a negative delay would be a warning. An episode that starts while "
        "the previous failure's alarm is still on is *masked*.\n\n"
    )
    write(
        "| Detector | Threshold | Normal-phase alarm samples | Episodes detected | "
        "Delay, median (range) | Alarm before the start | Masked by previous alarm | "
        "False alarm runs |\n"
        "|---|---:|---:|---:|---:|---:|---:|---:|\n"
    )
    for det, (dev, col, side) in DETECTORS.items():
        n = normal[normal["id"] == dev][col].dropna()
        t = test[test["id"] == dev].dropna(subset=[col])
        if side == "low":
            thr = float(n.quantile(Q))
            alarm, n_alarm = t[col] < thr, int((n < thr).sum())
        else:
            thr = float(n.quantile(1 - Q))
            alarm, n_alarm = t[col] > thr, int((n > thr).sum())
        out = score_alarms(t["ts"], alarm, failures, lookback_s=LOOKBACK_S, max_delay_s=MAX_DELAY_S)
        results[det] = out
        write(
            f"| {det} | {thr:.3g} | {n_alarm} of {len(n):,} | {out.detected} of {len(failures)} "
            f"| {fmt_s(out.delays)} | {out.warned_before} | {out.masked} | {out.false_episodes} |\n"
        )

    # Recovery lag: how long after the label clears does the receiver's OSNR return to normal?
    osnr_thr = float(nrx["osnr"].quantile(Q))
    lags = []
    for ep in failures:
        after = rx[(rx["ts"] > ep.end) & (rx["osnr"] >= osnr_thr)]
        if not after.empty:
            lags.append(float(after["ts"].iloc[0] - ep.end))
    write(
        f"\nRecovery: after the label clears, the receiver's OSNR was back above {osnr_thr:.3g} dB "
        f"after {fmt_s(lags).replace('+', '')} (median, range) over {len(lags)} episodes.\n"
    )

    # Lead time: was the receiver already abnormal in the minute before each failure?
    lo = float(nrx["osnr"].quantile(0.01))
    pre_low = pre_samples = pre_below = 0
    for ep in failures:
        pre = rx[(rx["ts"] >= ep.start - LOOKBACK_S) & (rx["ts"] < ep.start)]
        prev_end = max((e.end for e in failures if e.end < ep.start), default=None)
        if prev_end is not None:
            pre = pre[pre["ts"] > prev_end + MAX_DELAY_S]  # skip the previous failure's recovery
        below = int((pre["osnr"] < lo).sum())
        pre_low += int(below > 0)
        pre_samples += len(pre)
        pre_below += below
    share = 100 * pre_below / pre_samples if pre_samples else 0.0
    write(
        f"\nPrecursor check: the receiver's OSNR was below the normal phase's 1st percentile "
        f"({lo:.1f} dB) in {pre_below} of {pre_samples} samples ({share:.1f}%) taken in the "
        f"{LOOKBACK_S:.0f} s before a failure (counting only samples more than "
        f"{MAX_DELAY_S:.0f} s after the previous failure ended), touching {pre_low} of "
        f"{len(failures)} episodes. By definition 1% of normal-phase samples are below it.\n\n"
    )
    return results


def main() -> None:
    w = sys.stdout.write
    w("# M6 results: optical failure study (detection delay vs lead time)\n\n")
    w(
        f"Produced by `analysis/optical_failure_study.py` on {datetime.now(UTC):%Y-%m-%d}. Data: "
        "ARNO optical testbed failure datasets (Network-And-Services/optical-failure-dataset, "
        "commit 7f0e9c0), two Ericsson SPO 1400 transponders and four EDFA amplifiers over a "
        "240 km line, sampled about every 3.5 s. Timestamps have 1 s resolution, so delays below "
        "one sample interval (3.5 s) are not meaningful.\n\n"
    )
    w(
        "Labels: the dataset flags rows taken while the first amplifier's input power is too low, "
        "i.e. while an injected attenuation step is active. A failure episode is a run of flagged "
        "first-amplifier samples.\n\n"
    )
    for name, cfg in DATASETS.items():
        study(name, cfg, w)


if __name__ == "__main__":
    main()

"""Optical failure dataset (M6): loading, failure episodes, threshold alarms, delay and lead time.

The dataset (ARNO testbed, Scuola Superiore Sant'Anna) samples two transponders (BER, OSNR)
and four amplifiers (input and output power) about every 3.5 s. A wavelength selective switch
adds attenuation before the first amplifier to emulate failures; rows taken while the first
amplifier's input power is too low carry ``Failure = 1``.

Two different questions are kept apart on purpose:

* **Detection delay**: after a failure starts, how long until an alarm? Small is good.
* **Lead time**: does anything warn *before* the failure starts? An alarm counts as a warning
  only if it fires before the start and the metric was already outside its normal range then.
  With failures injected as sudden steps, the honest expectation is "no lead time", and the
  study reports whatever is measured.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

RECEIVER = "SPO2/18/11"  # end of the amplified line: what a customer's traffic would see
FIRST_AMP = "Ampli1"  # where the attenuation is applied, and what the label is based on
SAMPLE_S = 3.5


def load(path: Path) -> pd.DataFrame:
    """The CSV sorted by time (the file is not), with ``failure`` as a boolean."""
    df = pd.read_csv(path)
    df = df.rename(
        columns={
            "Timestamp": "ts",
            "Type": "type",
            "ID": "id",
            "BER": "ber",
            "OSNR": "osnr",
            "InputPower": "input_power",
            "OutputPower": "output_power",
            "Failure": "failure",
        }
    )
    df["failure"] = df["failure"].fillna(0).astype(bool)
    return df.sort_values(["ts", "id"], kind="stable").reset_index(drop=True)


@dataclass(frozen=True, slots=True)
class Episode:
    start: int  # unix seconds of the first flagged sample
    end: int  # unix seconds of the last flagged sample


def episodes(
    ts: pd.Series[int], flag: pd.Series[bool], max_gap_s: float = 2 * SAMPLE_S
) -> list[Episode]:
    """Contiguous runs of flagged samples; a gap longer than ``max_gap_s`` starts a new run."""
    times = ts[flag.to_numpy()].sort_values().to_numpy()
    if len(times) == 0:
        return []
    breaks = np.flatnonzero(np.diff(times) > max_gap_s)
    starts = np.concatenate(([0], breaks + 1))
    ends = np.concatenate((breaks, [len(times) - 1]))
    return [Episode(int(times[s]), int(times[e])) for s, e in zip(starts, ends, strict=True)]


@dataclass(frozen=True, slots=True)
class Outcome:
    detected: int
    delays: list[float]  # first alarm run start - episode start, for detected episodes
    warned_before: int  # detected episodes whose alarm run started before the episode
    masked: int  # episodes that start while an alarm from the previous failure is still on
    false_episodes: int  # alarm runs that start near no failure episode


def score_alarms(
    alarm_ts: pd.Series[int],
    alarm: pd.Series[bool],
    failures: list[Episode],
    *,
    lookback_s: float = 60.0,
    max_delay_s: float = 30.0,
) -> Outcome:
    """Match alarm *runs* (consecutive alarm samples) to failure episodes.

    A run that starts within ``max_delay_s`` after an episode ends belongs to that episode (the
    receiver can lag the label on recovery). For each episode, the first run starting between
    ``start - lookback`` (but after the previous episode's own window) and
    ``start + max_delay`` detects it; its start minus the episode start is the delay
    (negative = a warning before the failure). An episode that begins while a run from the
    previous failure is still on is *masked*: no new alarm can be seen, so it is neither a
    detection nor a miss and is reported separately.
    """
    runs = episodes(alarm_ts, alarm)
    ordered = sorted(failures, key=lambda e: e.start)
    detected = warned = masked = 0
    delays: list[float] = []
    prev_end: float | None = None
    for ep in ordered:
        lo = ep.start - lookback_s
        if prev_end is not None:
            lo = max(lo, prev_end + max_delay_s)
            still_on = any(r.start <= prev_end + max_delay_s and r.end >= ep.start for r in runs)
            if still_on:
                masked += 1
                prev_end = ep.end
                continue
        starts = [r.start for r in runs if lo <= r.start <= ep.start + max_delay_s]
        if starts:
            detected += 1
            delays.append(float(starts[0] - ep.start))
            warned += int(starts[0] < ep.start)
        prev_end = ep.end
    false = sum(
        not any(ep.start - lookback_s <= r.start <= ep.end + max_delay_s for ep in ordered)
        for r in runs
    )
    return Outcome(detected, delays, warned, masked, false)

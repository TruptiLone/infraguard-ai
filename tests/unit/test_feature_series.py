from datetime import UTC, datetime, timedelta

import pytest

from infraguard.features.series import (
    FeatureConfig,
    Sample,
    SeriesState,
    feature_id,
    run,
    step,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def s(
    i: int, value: float | None, *, counter: bool = True, boot: str = "b1", secs: int = 10
) -> Sample:
    return Sample(f"e{i}", T0 + timedelta(seconds=secs * i), value, counter, boot)


def test_counter_rate_per_second() -> None:
    _, rows = run(SeriesState(), [s(0, 100), s(1, 150), s(2, 250)])
    assert [r.value for r in rows] == [None, 5.0, 10.0]
    assert rows[0].flags == ("first_sample",)


def test_counter_decrease_is_a_reset_not_a_negative_rate() -> None:
    _, rows = run(SeriesState(), [s(0, 1000), s(1, 1100), s(2, 20), s(3, 120)])
    assert [r.value for r in rows] == [None, 10.0, None, 10.0]
    assert rows[2].flags == ("counter_reset",)


def test_new_boot_id_is_a_reset_even_if_counter_went_up() -> None:
    _, rows = run(SeriesState(), [s(0, 10), s(1, 20), s(2, 5000, boot="b2")])
    assert rows[2].value is None
    assert rows[2].flags == ("counter_reset",)


def test_gap_suppresses_rate() -> None:
    samples = [s(0, 0), s(1, 10), Sample("late", T0 + timedelta(minutes=5), 400, True, "b1")]
    _, rows = run(SeriesState(), samples, FeatureConfig(max_gap=timedelta(seconds=60)))
    assert rows[-1].value is None
    assert rows[-1].flags == ("gap",)


def test_out_of_order_within_a_batch_is_sorted() -> None:
    _, rows = run(SeriesState(), [s(2, 300), s(0, 100), s(1, 200)])
    assert [r.source_event_id for r in rows] == ["e0", "e1", "e2"]
    assert [r.value for r in rows] == [None, 10.0, 10.0]


def test_late_and_duplicate_samples_are_dropped_and_counted() -> None:
    state, _ = run(SeriesState(), [s(0, 100), s(1, 200)])
    state, rows = run(state, [s(1, 200), s(0, 100), s(2, 300)])
    assert [r.source_event_id for r in rows] == ["e2"]
    assert state.dropped_late == 2


def test_state_carries_across_batches_like_a_restart() -> None:
    one_shot, rows_a = run(SeriesState(), [s(i, i * 50.0) for i in range(6)])
    state, rows_b1 = run(SeriesState(), [s(i, i * 50.0) for i in range(3)])
    state, rows_b2 = run(state, [s(i, i * 50.0) for i in range(3, 6)])
    assert rows_a == rows_b1 + rows_b2
    assert one_shot == state


def test_missing_value_passes_through_without_touching_stats() -> None:
    state, rows = run(SeriesState(), [s(0, 5.0, counter=False), s(1, None, counter=False)])
    assert rows[1].value is None
    assert rows[1].flags == ("missing",)
    assert state.n == 1


def test_zscore_only_after_warmup_and_flags_spike() -> None:
    cfg = FeatureConfig(alpha=0.2, warmup=5)
    values = [10.0, 11.0, 9.0, 10.0, 11.0, 9.0, 10.0, 50.0]
    _, rows = run(SeriesState(), [s(i, v, counter=False) for i, v in enumerate(values)], cfg)
    assert all(r.zscore is None for r in rows[:5])
    assert rows[6].zscore is not None
    assert abs(rows[6].zscore) < 2
    assert rows[7].zscore is not None
    assert rows[7].zscore > 5


def test_flat_series_does_not_divide_by_zero() -> None:
    _, rows = run(SeriesState(), [s(i, 7.0, counter=False) for i in range(8)])
    assert rows[-1].zscore == 0.0


def test_ewma_converges_toward_level() -> None:
    _, rows = run(
        SeriesState(),
        [s(i, 100.0, counter=False) for i in range(30)]
        + [s(30 + i, 200.0, counter=False) for i in range(30)],
    )
    assert rows[29].ewma == pytest.approx(100.0)
    assert rows[-1].ewma == pytest.approx(200.0, rel=0.01)


def test_feature_ids_are_deterministic_and_versioned() -> None:
    assert feature_id("abc") == feature_id("abc")
    assert feature_id("abc") != feature_id("abd")
    _, row = step(SeriesState(), s(0, 1.0, counter=False))
    assert row is not None
    assert row.feature_id == feature_id("e0")

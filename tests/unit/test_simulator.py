from collections import defaultdict
from datetime import timedelta

import pytest

from infraguard.schemas import TelemetryEvent
from infraguard.simulator import FaultKind, Scenario, Simulator, build_leaf_spine
from infraguard.simulator.__main__ import demo_scenarios, main


def series(
    events: list[TelemetryEvent], device: str, metric: str, comp: str | None = None
) -> dict[int, float]:
    """step index -> value, for one time series."""
    t0 = events[0].event_time
    return {
        int((e.event_time - t0) / timedelta(seconds=10)): e.value  # type: ignore[misc]
        for e in events
        if e.device_id == device and e.metric_name == metric and e.component_id == comp
    }


class TestTopology:
    def test_default_lab_has_ten_devices(self) -> None:
        topo = build_leaf_spine()
        roles = defaultdict(int)
        for d in topo.devices:
            roles[d.role] += 1
        assert dict(roles) == {"spine": 2, "leaf": 4, "host": 4}

    def test_every_leaf_connects_to_every_spine(self) -> None:
        topo = build_leaf_spine()
        for leaf in ("leaf-01", "leaf-02", "leaf-03", "leaf-04"):
            assert {"spine-01", "spine-02"} <= set(topo.neighbors(leaf))

    def test_host_hangs_off_one_leaf(self) -> None:
        assert build_leaf_spine().neighbors("host-01") == ["leaf-01"]

    def test_rejects_bad_sizes(self) -> None:
        with pytest.raises(ValueError, match="at least one"):
            build_leaf_spine(spines=0)


class TestDeterminism:
    def test_same_seed_same_output(self) -> None:
        a = [e.to_json_bytes() for e in Simulator(build_leaf_spine(), seed=7).events(5)]
        b = [e.to_json_bytes() for e in Simulator(build_leaf_spine(), seed=7).events(5)]
        assert a == b

    def test_different_seed_different_values(self) -> None:
        a = [e.value for e in Simulator(build_leaf_spine(), seed=1).events(3)]
        b = [e.value for e in Simulator(build_leaf_spine(), seed=2).events(3)]
        assert a != b

    def test_event_ids_are_unique(self) -> None:
        events = list(Simulator(build_leaf_spine()).events(10))
        assert len({e.event_id for e in events}) == len(events)


class TestHealthyBehaviour:
    def test_counters_never_decrease_without_reboot(self) -> None:
        events = list(Simulator(build_leaf_spine()).events(30))
        s = series(events, "leaf-01", "interface_in_octets", "Ethernet1")
        values = [s[i] for i in sorted(s)]
        assert values == sorted(values)

    def test_optical_only_on_fabric_devices(self) -> None:
        events = list(Simulator(build_leaf_spine()).events(1))
        optical_devices = {e.device_id for e in events if e.metric_name == "optical_rx_power"}
        assert optical_devices
        assert not any(d.startswith("host") for d in optical_devices)


class TestFaults:
    def test_crc_burst_raises_error_rate_inside_window_only(self) -> None:
        sc = Scenario(FaultKind.CRC_BURST, "leaf-02", 10, 20, component_id="Ethernet1")
        events = list(Simulator(build_leaf_spine(), scenarios=[sc]).events(30))
        s = series(events, "leaf-02", "interface_crc_errors", "Ethernet1")
        during = s[19] - s[9]
        before = s[9] - s[0]
        after = s[29] - s[19]
        assert during >= 500
        assert before < 10
        assert after < 10

    def test_optical_degradation_is_gradual(self) -> None:
        sc = Scenario(FaultKind.OPTICAL_DEGRADATION, "spine-01", 0, 40, component_id="Ethernet3")
        events = list(Simulator(build_leaf_spine(), scenarios=[sc]).events(40))
        s = series(events, "spine-01", "optical_rx_power", "Ethernet3")
        assert s[39] < s[0] - 6
        assert s[20] < s[0] - 2  # already partly degraded halfway through

    def test_silent_device_emits_nothing_then_recovers(self) -> None:
        sc = Scenario(FaultKind.DEVICE_SILENT, "leaf-04", 5, 8)
        events = list(Simulator(build_leaf_spine(), scenarios=[sc]).events(10))
        steps = set(series(events, "leaf-04", "cpu_utilization"))
        assert steps == {0, 1, 2, 3, 4, 8, 9}

    def test_reboot_resets_counters_and_boot_id(self) -> None:
        sc = Scenario(FaultKind.REBOOT, "host-01", 5, 6)
        events = list(Simulator(build_leaf_spine(), scenarios=[sc]).events(10))
        s = series(events, "host-01", "interface_in_octets", "eth0")
        assert 5 not in s
        assert s[6] < s[4]
        boots = {e.boot_id for e in events if e.device_id == "host-01"}
        assert boots == {"host-01-boot1", "host-01-boot2"}

    def test_ground_truth_is_separate_and_timed(self) -> None:
        sc = Scenario(FaultKind.DEVICE_SILENT, "leaf-04", 5, 8)
        sim = Simulator(build_leaf_spine(), scenarios=[sc])
        (truth,) = sim.ground_truth()
        assert truth.start_time == sim.start + timedelta(seconds=50)
        assert truth.end_time == sim.start + timedelta(seconds=80)
        assert all("fault" not in e.model_dump_json() for e in sim.events(10))

    def test_unknown_interface_rejected(self) -> None:
        sc = Scenario(FaultKind.CRC_BURST, "leaf-02", 0, 1, component_id="Ethernet99")
        with pytest.raises(ValueError, match="no interface"):
            Simulator(build_leaf_spine(), scenarios=[sc])

    def test_scenario_needs_component(self) -> None:
        with pytest.raises(ValueError, match="component_id"):
            Scenario(FaultKind.CRC_BURST, "leaf-02", 0, 1)


def test_cli_writes_jsonl_and_truth(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    truth = tmp_path / "truth.json"
    assert main(["--steps", "2", "--truth", str(truth)]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines
    TelemetryEvent.model_validate_json(lines[0])
    assert len(truth.read_text()) > 0
    assert len(demo_scenarios()) == 4

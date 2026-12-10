"""The agent loop, its tools and its guardrails, with a scripted model (M11, ADR-021/022).

No API key and no network: the model is ``ScriptedModel`` and the InfraGuard API is a fake
httpx transport. What is under test is everything around the model.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from infraguard.agents import audit
from infraguard.agents.crew import FIX, ROLES, SPECIALISTS, fix_task, task_for
from infraguard.agents.guardrails import ACTIONS, check
from infraguard.agents.loop import AgentSpec, Budget, run_agent
from infraguard.agents.model import ClaudeModel, RecordingModel, ScriptedModel
from infraguard.agents.reader import InfraGuardReader, ReaderError, clip
from infraguard.agents.tools import READ_TOOLS, observed_ids
from tests.agent_script import FakeApi, call, crew_script, msg, submit, text


def spec(role: str) -> AgentSpec:
    r = ROLES[role]
    return AgentSpec(r.name, r.system, r.tools, r.report)


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


@pytest.fixture
def reader(api: FakeApi) -> InfraGuardReader:
    return InfraGuardReader(api.client(), "read-key")


def run(role: str, script: list[dict[str, Any]], reader: InfraGuardReader, **kw: Any) -> Any:
    events: list[tuple[str, dict[str, Any]]] = []
    result = run_agent(
        spec(role),
        task_for("incident", "inc-test", {"devices": ["leaf-01", "spine-01"]}),
        ScriptedModel(script),
        reader,
        READ_TOOLS,
        kw.get("budget", Budget()),
        lambda a, d: events.append((a, d)),
    )
    return result, events


def test_analyst_reads_then_reports(reader: InfraGuardReader, api: FakeApi) -> None:
    result, events = run("telemetry_analyst", crew_script()["telemetry_analyst"], reader)
    assert result.status == "submitted"
    assert result.tool_calls == 3
    assert result.observed == {"leaf-01", "spine-01"}
    assert [a for a, _ in events].count("tool_call") == 3
    assert events[-1][0] == "report"
    assert {r.method for r in api.requests} == {"GET"}
    # The metrics tool sends a summary, not every sample.
    metrics_call = next(d for a, d in events if a == "tool_call" and d["tool"] == "device_metrics")
    assert metrics_call["ok"] is True


def test_a_tool_outside_the_role_is_refused_and_never_called(
    reader: InfraGuardReader, api: FakeApi
) -> None:
    script = [
        msg(call("device_config_status", device_id="leaf-01")),  # not a root-cause tool
        msg(call("apply_config", device_id="leaf-01", config="telnet on")),  # no such tool
        crew_script()["root_cause_investigator"][-1],
    ]
    result, events = run("root_cause_investigator", script, reader)
    assert result.status == "submitted"
    assert result.refused_tools == ["device_config_status", "apply_config"]
    assert api.requests == []
    assert [a for a, _ in events].count("tool_refused") == 2


def test_the_model_sees_the_refusal_as_an_error_result(reader: InfraGuardReader) -> None:
    model = ScriptedModel(
        [msg(call("apply_config", x=1)), crew_script()["root_cause_investigator"][-1]]
    )
    run_agent(spec("root_cause_investigator"), "task", model, reader, READ_TOOLS)
    result_block = model.requests[1]["messages"][-1]["content"][0]
    assert result_block["is_error"] is True
    assert "not available" in result_block["content"]


def test_bad_identifiers_never_reach_the_api(reader: InfraGuardReader, api: FakeApi) -> None:
    script = [
        msg(call("device_health", device_id="../../admin")),
        msg(call("device_health", device_id="leaf-01?state=x")),
        crew_script()["root_cause_investigator"][-1],
    ]
    result, events = run("root_cause_investigator", script, reader)
    assert result.status == "submitted"
    assert api.requests == []
    assert all(not d["ok"] for a, d in events if a == "tool_call")


def test_tool_call_budget(reader: InfraGuardReader) -> None:
    script = [msg(call("get_incident", incident_id="inc-test")) for _ in range(3)]
    script.append(crew_script()["root_cause_investigator"][-1])
    result, events = run("root_cause_investigator", script, reader, budget=Budget(8, 2, 60_000))
    assert result.status == "submitted"
    assert result.tool_calls == 2
    assert any(d.get("reason") == "tool call budget" for a, d in events if a == "tool_refused")


def test_token_budget_ends_the_run(reader: InfraGuardReader) -> None:
    script = [msg(call("get_incident", incident_id="inc-test"), tokens=2_000) for _ in range(5)]
    result, _ = run("root_cause_investigator", script, reader, budget=Budget(8, 12, 4_000))
    assert result.status == "budget_exceeded"
    assert result.report is None


def test_turn_limit_ends_the_run(reader: InfraGuardReader) -> None:
    script = [msg(call("get_incident", incident_id="inc-test")) for _ in range(3)]
    result, _ = run("root_cause_investigator", script, reader, budget=Budget(3, 12, 60_000))
    assert result.status == "no_report"


def test_one_nudge_then_give_up(reader: InfraGuardReader) -> None:
    nudged = [msg(text("I think it is the link."), stop="end_turn")]
    nudged.append(crew_script()["root_cause_investigator"][-1])
    assert run("root_cause_investigator", nudged, reader)[0].status == "submitted"
    silent = [msg(text("hmm"), stop="end_turn"), msg(text("still hmm"), stop="end_turn")]
    assert run("root_cause_investigator", silent, reader)[0].status == "no_report"


def test_refusal_and_model_errors_end_the_run_cleanly(reader: InfraGuardReader) -> None:
    refused = [msg(text(""), stop="refusal")]
    assert run("root_cause_investigator", refused, reader)[0].status == "refused"
    result, _ = run("root_cause_investigator", [], reader)  # scripted model has nothing left
    assert result.status == "model_error"


def test_incomplete_report_is_sent_back(reader: InfraGuardReader) -> None:
    script = [submit(summary="only a summary"), crew_script()["root_cause_investigator"][-1]]
    result, _ = run("root_cause_investigator", script, reader)
    assert result.status == "submitted"
    assert result.turns == 2


def test_reader_is_get_only_and_stays_inside_the_api(reader: InfraGuardReader) -> None:
    public = {n for n in dir(InfraGuardReader) if not n.startswith("_")}
    assert public == {"connect", "get"}
    with pytest.raises(ReaderError):
        reader.get("/admin")
    with pytest.raises(ReaderError, match="401"):
        InfraGuardReader(FakeApi().client(), "wrong-key").get("/api/v1/health")


def test_clip_marks_truncation() -> None:
    assert clip({"a": 1}) == '{"a":1}'
    long = clip({"x": "y" * 100}, limit=20)
    assert long.startswith('{"x":"yyyyyyy')
    assert "truncated" in long


def test_observed_ids_walks_nested_answers() -> None:
    from tests.agent_script import INCIDENT

    assert observed_ids(INCIDENT) == {"leaf-01", "spine-01"}


def test_roles_only_hold_read_tools_and_strict_reports() -> None:
    assert set(SPECIALISTS) == {
        "telemetry_analyst",
        "root_cause_investigator",
        "config_security_checker",
    }
    for role in ROLES.values():
        assert set(role.tools) <= set(READ_TOOLS)
        tool = spec(role.name).submit_tool()
        assert tool["strict"] is True
        assert tool["input_schema"]["required"] == sorted(role.report)
    assert FIX.tools == ()
    assert set(ROLES[FIX.name].report["action"]["enum"]) == set(ACTIONS)


# --- guardrails ----------------------------------------------------------------------------

REPORTS = {
    "root_cause_investigator": {"root_device": "leaf-01", "peer_device": "spine-01"},
    "config_security_checker": {"config_changed": False, "devices": []},
}
KNOWN = {"leaf-01", "spine-01"}


def proposal(**kw: Any) -> dict[str, Any]:
    return {
        "action": "check_link",
        "target": "leaf-01",
        "rationale": "r",
        "risk": "low",
        "rollback": "nothing to undo",
    } | kw


def test_a_grounded_proposal_passes() -> None:
    c = check(proposal(), REPORTS, KNOWN)
    assert c.allowed
    assert c.action == "check_link"
    assert not c.automated


def test_an_invented_target_is_downgraded_to_investigate() -> None:
    c = check(proposal(target="leaf-99"), REPORTS, KNOWN)
    assert c.action == "investigate"
    assert c.proposed_action == "check_link"
    assert "did not appear" in c.violations[0]


def test_reports_naming_unseen_devices_block_any_change() -> None:
    reports = REPORTS | {"telemetry_analyst": {"observations": [{"device_id": "ghost-7"}]}}
    c = check(proposal(), reports, KNOWN)
    assert c.action == "investigate"
    assert c.ungrounded == {"telemetry_analyst": ["ghost-7"]}


def test_restore_baseline_needs_a_reported_change_on_that_device() -> None:
    assert check(proposal(action="restore_baseline"), REPORTS, KNOWN).action == "investigate"
    changed = REPORTS | {
        "config_security_checker": {"config_changed": True, "devices": ["leaf-01"]}
    }
    c = check(proposal(action="restore_baseline"), changed, KNOWN)
    assert c.allowed
    assert c.automated


def test_drain_needs_the_root_and_changes_need_a_rollback() -> None:
    assert check(proposal(action="drain_device", target="spine-01"), REPORTS, KNOWN).violations
    c = check(proposal(action="drain_device", rollback=" "), REPORTS, KNOWN)
    assert any("rollback" in v for v in c.violations)
    assert check(proposal(action="drain_device"), REPORTS, KNOWN).allowed


def test_no_proposal_is_investigate() -> None:
    c = check(None, REPORTS, KNOWN)
    assert c.action == "investigate"
    assert c.violations == ["no proposal was submitted"]


def test_crew_end_to_end_with_scripted_model(reader: InfraGuardReader) -> None:
    script = crew_script()
    reports, known = {}, {"leaf-01", "spine-01"}
    for role in sorted(SPECIALISTS):
        result, _ = run(role, script[role], reader)
        assert result.status == "submitted", role
        reports[role] = result.report
        known |= result.observed
    fix = run_agent(
        spec(FIX.name),
        fix_task("incident", "inc-test", reports),
        ScriptedModel(script[FIX.name]),
        None,
        READ_TOOLS,
    )
    c = check(fix.report, reports, known)
    assert c.allowed
    assert (c.action, c.target) == ("check_link", "leaf-01")


# --- model adapters ------------------------------------------------------------------------


class FakeSdk:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}
        self.beta = self
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        from anthropic.types.beta import BetaMessage

        self.kwargs = kwargs
        return BetaMessage.model_validate(submit(summary="s"))


def test_claude_model_request_shape() -> None:
    sdk = FakeSdk()
    tools = [READ_TOOLS["get_incident"].param()]
    ClaudeModel(sdk, effort="high").respond(system="sys", messages=[], tools=tools)
    k = sdk.kwargs
    assert k["model"] == "claude-opus-5-5"
    assert k["thinking"] == {"type": "adaptive"}
    assert k["output_config"] == {"effort": "high"}
    assert k["fallbacks"] == "default"
    assert k["tools"][0]["strict"] is True
    assert "tool_choice" not in k  # forced tool choice is rejected by this model


def test_recorded_responses_replay_identically(tmp_path: Path, reader: InfraGuardReader) -> None:
    path = tmp_path / "rec.json"
    script = crew_script()["root_cause_investigator"]
    first, _ = run_agent_with(RecordingModel(ScriptedModel(script), path), reader)
    second, _ = run_agent_with(ScriptedModel.load(path), reader)
    assert first.report == second.report
    assert len(json.loads(path.read_text())) == len(script)


def run_agent_with(model: Any, reader: InfraGuardReader) -> Any:
    return run_agent(spec("root_cause_investigator"), "t", model, reader, READ_TOOLS), None


# --- audit chain ---------------------------------------------------------------------------


def chain(n: int) -> list[audit.AuditRow]:
    from datetime import UTC, datetime

    rows, prev = [], audit.GENESIS
    for i in range(n):
        h = audit.entry_hash("run", i, "a", "act", {"i": i}, prev)
        rows.append(audit.AuditRow("run", i, datetime.now(UTC), "a", "act", {"i": i}, prev, h))
        prev = h
    return rows


def test_audit_chain_detects_edits_and_gaps() -> None:
    rows = chain(4)
    assert audit.verify(rows) is None
    edited = list(rows)
    r = edited[2]
    edited[2] = audit.AuditRow(
        r.run_id, r.seq, r.at, r.actor, r.action, {"i": 99}, r.prev_hash, r.hash
    )
    assert audit.verify(edited) == 2
    assert audit.verify(rows[:1] + rows[2:]) == 2  # a deleted row breaks the next link

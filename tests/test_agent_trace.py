"""Native trace isolation, provider fields and long-lived seat identities."""

import json
from types import SimpleNamespace

import pytest

from magebench.game.agent_trace import external_trace
from magebench.game.export_llm_events import read_llm_events
from magebench.game.game_export_types import AgentActivityEvent, _llm_event_from_dict, game_export_to_jsonable
from magebench.game.game_log import GameLogWriter, merge_game_log
from magebench.pilot.pilot import _reasoning_fields


def _record(**fields):
    return {
        "ts": "2026-01-01T08:00:01Z",
        "type": "llm_response",
        "session_id": "private-session",
        "turn_id": "private-turn",
        "model_call_ids": [],
        "native": {"id": "private-record"},
        "public": {},
        **fields,
    }


def _capture(directory, *records):
    with external_trace(directory, "Alice", ("seat-credential",)) as capture:
        for record in records:
            capture(json.dumps(record))


def test_only_explicit_game_text_and_metrics_leave_the_adapter(tmp_path):
    (tmp_path / "manifest.json").write_text(json.dumps({"game_id": "duel", "seats": ["Alice"]}))
    (tmp_path / "seat-0-mcp.jsonl").touch()
    (tmp_path / "Alice_external.log").write_text("private-terminal")
    (tmp_path / "workspace").write_text("private-workspace")
    _capture(
        tmp_path,
        _record(
            native={
                "id": "private-response",
                "headers": {"Authorization": "auth-credential"},
                "environment": {"PATH": "private-path"},
                "config": [{"apiKey": "key-credential", "refreshToken": "refresh-credential"}],
                "prompt": "private-instructions",
                "endpoint": "seat-credential",
            },
            public={
                "assistant_text": "Hold priority for Bearer of Silence.",
                "reasoning_text": "I can respond.",
                "reasoning_summary": "Keep mana open.",
                "latency_ms": 1500,
                "usage": {"completion_tokens": 32, "reasoning_tokens": 19, "cached_tokens": 0},
            },
        ),
        _record(type="shell", native={"command": "private-command", "output": "private-output"}),
        _record(type="tool", native={"file": "private-file"}),
        _record(type="subagent", native={"task": "private-task"}),
        _record(type="compaction"),
        _record(type="restart", session_id="private-second"),
        _record(session_id="private-second", public={"assistant_text": "seat-credential Bearer test-credential"}),
    )
    trace_path = tmp_path / "Alice_llm_trace.jsonl"
    raw = trace_path.read_text()
    assert trace_path.stat().st_mode & 0o077 == 0
    assert "credential" not in raw
    assert "private-command" in raw and "private-output" in raw and "private-instructions" in raw
    trace = [json.loads(line) for line in raw.splitlines()]
    assert [e["seq"] for e in trace] == list(range(1, 8))
    assert all((e["player"], e["game_id"], e["seat"]) == ("Alice", "duel", 0) for e in trace)

    merge_game_log(tmp_path)
    assert "private-" not in (tmp_path / "game.jsonl").read_text()
    events, _, _, counts, _ = read_llm_events(tmp_path, seats=["Alice"])
    assert not counts and len(events) == len(trace)
    assert "private-" not in json.dumps(events) and "credential" not in json.dumps(events)
    assert events[0]["ts"] == "2026-01-01T00:00:01-08:00"
    assert events[0]["reasoning"] == "Hold priority for Bearer of Silence."
    assert events[0]["thinking"] == "I can respond."
    assert events[0]["reasoning_summary"] == "Keep mana open."
    assert events[0]["reasoning_status"] == "emitted"
    assert events[0]["usage"] == trace[0]["record"]["public"]["usage"]
    assert events[0]["latency_ms"] == 1500
    assert [e["activity"] for e in events[1:-1]] == ["shell", "tool", "subagent", "compaction", "restart"]
    assert [e["agent_session"] for e in events] == [1, 1, 1, 1, 1, 2, 2]
    assert {e["agent_turn"] for e in events} == {1}
    assert events[-1]["reasoning_status"] == "unavailable"


@pytest.mark.parametrize(
    "invalid",
    [
        {"public": {"command": "sensitive"}},
        {"public": {"assistant_text": {"file": "sensitive"}}},
        {"type": "shell", "public": {"assistant_text": "sensitive"}},
        {"public": {"usage": {"prompt_tokens": True}}},
        {"public": {"usage": {"output": "sensitive"}}},
        {"public": {"latency_ms": -1}},
        {"public": {"cost_usd": -1}},
        {"public": {"cost_usd": True}},
        {"public": {"cost_usd": "private"}},
        {"public": {"cost_usd": float("inf")}},
        {"public": {"cost_usd": float("nan")}},
        {"type": "shell", "public": {"cost_usd": 0}},
        {"model_call_ids": ["repeated", "repeated"]},
        {"ts": "2026-01-01T08:00:01"},
        {"session_id": ""},
        {"type": "unknown"},
    ],
)
def test_reject_malformed_trace_without_forwarding_its_payload(tmp_path, invalid):
    with pytest.raises(ValueError, match="Invalid native trace for Alice at line 2"):
        _capture(tmp_path, _record(), _record(**invalid))
    assert len((tmp_path / "Alice_llm.jsonl").read_text().splitlines()) == 1


@pytest.mark.parametrize("charge", [0, 0.5])
def test_compaction_cost_survives_capture_and_replay_export(tmp_path, charge):
    (tmp_path / "seat-0-mcp.jsonl").write_text("")
    _capture(
        tmp_path,
        _record(public={"cost_usd": 0.25}),
        _record(type="compaction", public={"cost_usd": charge, "usage": {"prompt_tokens": 100}}),
        _record(public={"cost_usd": 0.125}),
    )

    events, costs, _, _, _ = read_llm_events(tmp_path, seats=["Alice"])
    assert [event["cost_usd"] for event in events] == [0.25, charge, 0.125]
    assert sum(event["cost_usd"] for event in events) == costs["Alice"] == 0.375 + charge
    compaction = _llm_event_from_dict(events[1])
    assert isinstance(compaction, AgentActivityEvent) and compaction.activity == "compaction"
    assert compaction.cost_usd == charge
    assert game_export_to_jsonable(compaction) == events[1]


def test_reopened_external_stream_continues_session_numbers(tmp_path):
    _capture(tmp_path, _record(public={"cost_usd": 0.25}), _record(type="restart", session_id="second"))
    _capture(tmp_path, _record(public={"cost_usd": 0}), _record(turn_id="another-turn", public={"cost_usd": 0.5}))
    events = [json.loads(line) for line in (tmp_path / "Alice_llm.jsonl").read_text().splitlines()]
    assert events[-1]["cumulative_cost_usd"] == 0.75
    assert json.loads((tmp_path / "Alice_cost.json").read_text()) == {"cost_usd": 0.75}
    assert [(e["seq"], e["agent_session"], e["agent_turn"]) for e in events] == [
        (1, 1, 1),
        (2, 2, 1),
        (3, 3, 1),
        (4, 3, 2),
    ]


def test_pilot_reopen_resumes_both_counters_and_redacts_credentials(tmp_path):
    for session in (1, 2):
        with GameLogWriter(tmp_path, "Alice", secrets=("provider-secret", "seat-secret")) as log:
            assert log.session == session
            assert log.last_cumulative_cost_usd() == (session - 1) * 0.5
            seq = log.emit(
                "llm_response",
                reasoning="provider-secret seat-secret",
                agent_session=log.session,
                agent_turn=1,
                cumulative_cost_usd=session * 0.5,
            )
            assert seq == session
    assert "secret" not in (tmp_path / "Alice_llm.jsonl").read_text()


def test_pilot_preserves_text_summary_and_missing_reasoning_separately():
    assert _reasoning_fields(SimpleNamespace(reasoning_content="a")) == {"thinking": "a"}
    assert _reasoning_fields(SimpleNamespace(reasoning="b")) == {"thinking": "b"}
    assert _reasoning_fields(SimpleNamespace(content="Assistant text")) == {}
    blocks = [
        {"type": "reasoning.summary", "summary": "First"},
        {"type": "reasoning.encrypted", "data": "private"},
        {"type": "reasoning.summary", "summary": "Second"},
    ]
    assert _reasoning_fields(SimpleNamespace(reasoning="First Second", reasoning_details=blocks)) == {
        "reasoning_summary": "First\nSecond"
    }
    assert _reasoning_fields(SimpleNamespace(reasoning_details=blocks[1:2])) == {}

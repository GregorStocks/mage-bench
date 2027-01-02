"""Joining game-scoped bridge records to native agent events and server queries."""

import json
from pathlib import Path

import pytest

from magebench.game.export_decisions import build_decisions, seat_cancellations
from magebench.game.export_game import GameExportError, _read_server_events
from magebench.game.export_llm_events import read_llm_events
from magebench.game.harness_epoch import HARNESS_EPOCH


def _write(path: Path, *rows: dict):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def _call(seq, game_seq, *, seat=0, tool="pass_priority", args=None, **fields):
    return {
        "type": "tool_call",
        "player": ["Alice", "Bob"][seat],
        "game_id": "duel",
        "seat": seat,
        "seq": seq,
        "call_id": f"duel:{seat}:{seq}",
        "rpc_id": 1,
        "started_at": f"2026-01-01T08:00:0{seq}Z",
        "ts": f"2026-01-01T08:00:0{seq}.001Z",
        "latency_ms": 1,
        "tool": tool,
        "arguments": {} if args is None else args,
        "text": "private card reference",
        "result": {"game_seq": game_seq, "action_pending": True, "message": "Select attackers"},
        "game_seq": game_seq,
        **fields,
    }


def _response(player):
    return {
        "type": "llm_response",
        "player": player,
        "seq": 42,
        "ts": "2026-01-01T00:00:01.100-08:00",
        "reasoning": f"{player} explains",
        "cumulative_cost_usd": 0.20,
    }


def test_identical_native_ids_on_two_seats_and_one_response_across_two_decisions(tmp_path):
    for seat, player in enumerate(["Alice", "Bob"]):
        _write(
            tmp_path / f"{player}_llm.jsonl",
            {**_response(player), "model_call_ids": ["third", "first", "second"]},
            {"type": "tool_call", "player": player, "tool": "choose_action", "result": "pilot copy"},
        )
        _write(
            tmp_path / f"seat-{seat}-mcp.jsonl",
            _call(1, 5 + seat, seat=seat),
            _call(2, 5 + seat, seat=seat, tool="get_action_choices", response_seq=42, model_call_id="first"),
            _call(
                3,
                10 + seat,
                seat=seat,
                tool="choose_action",
                args={"attackers": "all"},
                response_seq=42,
                model_call_id="second",
                result={
                    "game_seq": 10 + seat,
                    "success": True,
                    "action_pending": True,
                    "response_type": "multi_amount",
                    "items": [{"description": "Lion", "min": 0, "max": 2}],
                    "total_min": 2,
                    "total_max": 2,
                },
            ),
            _call(
                4,
                12,
                seat=seat,
                tool="choose_action",
                args={"amounts": [2]},
                response_seq=42,
                model_call_id="third",
                result={"success": True, "game_seq": 12},
            ),
        )

    events, costs, _, counts, thinking = read_llm_events(tmp_path, seats=["Alice", "Bob"])
    assert costs == {"Alice": 0.20, "Bob": 0.20}
    assert counts == {"Alice": (4, 0), "Bob": (4, 0)}
    assert sum(thinking.values()) == pytest.approx(3.0)
    assert len(events) == 10
    assert "private card reference" not in json.dumps(events)
    assert "pilot copy" not in json.dumps(events)
    for player in ("Alice", "Bob"):
        assert [e["model_call_index"] for e in events if e["player"] == player and "response_seq" in e] == [1, 2, 0]
    assert "model_call_id" not in json.dumps(events)
    snapshots = [{"seq": seq} for seq in [5, 6, 10, 11]]
    decisions = build_decisions(snapshots, [], events, HARNESS_EPOCH)
    assert [d.action_seq for d in decisions] == [5, 6, 10, 11]
    assert [d.snapshot_index for d in decisions] == [0, 1, 2, 3]
    for decision in decisions:
        linked = [events[i] for i in decision.llm_event_indices]
        assert {e["player"] for e in linked} == {decision.player}
        (response,) = [e for e in linked if e["type"] == "llm_response"]
        assert response["reasoning"] == f"{decision.player} explains"
        assert {e["response_seq"] for e in linked if "response_seq" in e} == {response["seq"]}
        if decision.response_type == "multi_amount":
            assert decision.items[0].description == "Lion"
            assert decision.total_min == decision.total_max == 2
            assert decision.chosen_args == {"amounts": [2]}
        else:
            assert decision.chosen_args == {"attackers": "all"}


def test_overlapping_calls_and_protocol_errors_are_exported_once_in_request_order(tmp_path):
    blocked = _call(1, 2, ts="2026-01-01T08:00:05Z", latency_ms=4000)
    denied = _call(2, 2, tool="unlisted", rpc_error={"code": -32603, "message": "Unknown tool: unlisted"})
    del denied["result"], denied["text"]
    _write(tmp_path / "seat-0-mcp.jsonl", denied, blocked)
    events, _, _, counts, _ = read_llm_events(tmp_path, seats=["Alice"])
    assert counts == {"Alice": (1, 1)}
    assert [e["mcp_seq"] for e in events] == [1, 2]
    assert json.loads(events[1]["result"]) == {
        "success": False,
        "error_code": -32603,
        "error": "Unknown tool: unlisted",
    }
    with pytest.raises(ValueError, match="Missing server snapshot"):
        build_decisions([{"seq": 1}], [], events, HARNESS_EPOCH)


@pytest.mark.parametrize("prompt_seq", [10, 50])
def test_activity_during_blocked_pass_uses_only_completed_results(tmp_path, prompt_seq):
    def work(seq, second, activity):
        return {
            "player": "Alice",
            "seq": seq,
            "type": "agent_activity",
            "activity": activity,
            "ts": f"2026-01-01T08:00:0{second}.500Z",
        }

    _write(
        tmp_path / "Alice_llm.jsonl",
        work(1, 2, "shell"),
        {**_response("Alice"), "seq": 2, "ts": "2026-01-01T08:00:02.750Z"},
        work(3, 4, "subagent"),
        work(4, 6, "compaction"),
        {**_response("Alice"), "ts": "2026-01-01T08:00:07Z"},
    )
    _write(
        tmp_path / "seat-0-mcp.jsonl",
        _call(1, 5, tool="get_game_state", result={"game_seq": 5}),
        # A second read finishes while the pass is blocked.
        _call(3, 10, tool="get_game_state", response_seq=2, result={"game_seq": 10}),
        _call(2, prompt_seq, ts="2026-01-01T08:00:06Z", latency_ms=4000),
        _call(
            4,
            55,
            started_at="2026-01-01T08:00:08Z",
            ts="2026-01-01T08:00:08.001Z",
            tool="choose_action",
            args={"choice": "no"},
            response_seq=42,
            result={"success": True},
        ),
    )
    events, *_ = read_llm_events(tmp_path, seats=["Alice"])
    assert [e["mcp_seq"] for e in events if e["type"] == "tool_call"] == [1, 2, 3, 4]
    assert [(e["activity"], e["game_seq"]) for e in events if e["type"] == "agent_activity"] == [
        ("shell", 5),
        ("subagent", 10),
        ("compaction", prompt_seq),
    ]
    (decision,) = build_decisions([{"seq": prompt_seq}], [], events, HARNESS_EPOCH)
    linked = [events[i] for i in decision.llm_event_indices]
    assert [e["mcp_seq"] for e in linked if e["type"] == "tool_call"] == [2, 4]
    assert [e["game_seq"] for e in linked if e["type"] == "llm_response"] == [prompt_seq]
    assert [e["activity"] for e in linked if e["type"] == "agent_activity"] == ["compaction"]
    assert linked[-1]["response_seq"] == linked[-2]["seq"]


def test_state_reference_is_expanded_in_write_order_before_sorting(tmp_path):
    path = tmp_path / "server_game_events.jsonl"
    reference = {"type": "decision", "seq": 2, "state_hash": "same"}
    end = {"type": "game_end", "seq": 9, "winner": "Bob"}
    _write(
        path,
        {"type": "decision", "seq": 3, "state": {"turn": 2}},
        reference,
        {"type": "decision", "seq": 1, "state": {"turn": 1}},
        end,
    )
    snapshots, _, _, _ = _read_server_events(tmp_path)
    assert snapshots == [{"seq": 1, "turn": 1}, {"seq": 2, "turn": 2}, {"seq": 3, "turn": 2}]
    _write(path, reference, end)
    with pytest.raises(GameExportError, match="state_hash without a previous decision"):
        _read_server_events(tmp_path)


@pytest.mark.parametrize(
    ("rows", "error"),
    [
        ([_call(1, 2), _call(1, 2)], "duplicate MCP call"),
        ([_call(2, 2)], "gap in MCP"),
        ([_call(1, 2, seat=1)], "expected MCP call for seat"),
        ([_call(1, 2, game_id="other", call_id="other:0:1")], "different games"),
        ([_call(1, 2, result={"game_seq": 3})], "inconsistent MCP game_seq"),
        ([_call(1, 2, args="invalid")], "invalid MCP arguments"),
        ([_call(1, 2, response_seq=9)], "Missing native response"),
    ],
)
def test_reject_invalid_records(tmp_path, rows, error):
    _write(tmp_path / "manifest.json", {"game_id": "duel", "seats": ["Alice"]})
    _write(tmp_path / "Alice_llm.jsonl", _response("Alice"))
    _write(tmp_path / "seat-0-mcp.jsonl", *rows)
    with pytest.raises(ValueError, match=error):
        read_llm_events(tmp_path, seats=["Alice"])


def test_runner_log_cannot_substitute_for_missing_bridge_log(tmp_path):
    _write(tmp_path / "Alice_llm.jsonl", _response("Alice"))
    with pytest.raises(ValueError, match="expected one MCP log"):
        read_llm_events(tmp_path, seats=["Alice"])


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"game_id": "different"}, "another game or seat"),
        ({"seat": 1}, "another game or seat"),
        ({"model_call_ids": ["unrelated"]}, "Unknown model call"),
    ],
)
def test_native_identity_must_agree_with_the_bridge(tmp_path, change, error):
    _write(tmp_path / "Alice_llm.jsonl", {**_response("Alice"), "game_id": "duel", "seat": 0, **change})
    _write(tmp_path / "seat-0-mcp.jsonl", _call(1, 5, response_seq=42, model_call_id="actual"))
    with pytest.raises(ValueError, match=error):
        read_llm_events(tmp_path, seats=["Alice"])


def test_decision_keeps_work_before_dispatch_in_order_without_model_call_ids(tmp_path):
    _write(
        tmp_path / "Alice_llm.jsonl",
        {**_response("Alice"), "seq": 1, "reasoning": "Check mana."},
        {**_response("Alice"), "seq": 2, "ts": "2026-01-01T08:00:01.200Z"},
        {
            "player": "Alice",
            "seq": 3,
            "type": "agent_activity",
            "activity": "shell",
            "ts": "2026-01-01T08:00:01.300Z",
        },
    )
    _write(
        tmp_path / "seat-0-mcp.jsonl",
        _call(1, 5),
        _call(2, 7, response_seq=2, tool="choose_action", args={"choice": "no"}, result={"success": True}),
    )
    events, *_ = read_llm_events(tmp_path, seats=["Alice"])
    (decision,) = build_decisions([{"seq": 5}], [], events, HARNESS_EPOCH)
    assert decision.llm_event_indices == [0, 1, 2, 3, 4]
    assert events[4]["response_seq"] == events[2]["seq"]
    assert all(e["game_seq"] == 5 for e in events[:4])


def test_partial_batch_advances_to_a_new_prompt_without_stealing_its_answer(tmp_path):
    _write(
        tmp_path / "seat-0-mcp.jsonl",
        _call(1, 5),
        _call(
            2,
            7,
            tool="choose_action",
            args={"attackers": ["p1", "p2"]},
            result={
                "success": False,
                "error_code": "batch_failed",
                "declared": ["p1"],
                "failed": [{"id": "p2", "reason": "unknown short ID"}],
                "action_pending": True,
                "message": "Confirm attackers",
                "response_type": "boolean",
                "game_seq": 7,
            },
        ),
        _call(3, 8, tool="choose_action", args={"choice": "yes"}, result={"success": True, "game_seq": 8}),
    )
    events, _, _, counts, _ = read_llm_events(tmp_path, seats=["Alice"])
    assert counts == {"Alice": (2, 1)}
    first, confirmation = build_decisions([{"seq": 5}, {"seq": 7}], [], events, HARNESS_EPOCH)
    assert first.chosen_args == {"attackers": ["p1", "p2"]}
    assert first.action_result["declared"] == ["p1"]
    assert first.llm_event_indices == [0, 1]
    assert confirmation.chosen is True
    assert confirmation.llm_event_indices == [1, 2]


def test_delayed_cancellation_does_not_mark_mana_or_the_next_spell(tmp_path):
    def prompt(seq, action, card):
        return {
            "game_seq": seq,
            "action_pending": True,
            "message": "Play spells and abilities",
            "response_type": "index",
            "choices": [{"index": 0, "id": card, "name": card, "action": action}],
        }

    picked = {"action_taken": "selected_0", "success": True}
    payment = {**prompt(2, "activate", "p2"), "action_type": "GAME_PLAY_MANA", "message": "Pay {1}"}
    calls = [
        _call(1, 1, result=prompt(1, "cast", "p1")),
        _call(2, 2, tool="choose_action", args={"choice": "p1"}, result={**picked, **payment}),
        _call(3, 3, tool="choose_action", args={"choice": "p2"}, result={**picked, **prompt(3, "cast", "p3")}),
        _call(
            4,
            3,
            tool="choose_action",
            args={"choice": "p1"},
            result={
                "game_seq": 3,
                "error": "stale ID",
                "recent_chat": ["[System] Spell cancelled — not enough mana to complete payment."],
            },
        ),
        _call(5, 4, tool="choose_action", args={"choice": "p3"}, result={**picked, "game_seq": 4}),
    ]
    _write(tmp_path / "seat-0-mcp.jsonl", *calls)
    _write(tmp_path / "seat-0.jsonl", {"ts": "2026-01-01T08:00:02.0005Z", "method": "SPELL_CANCELLED"})
    events, *_ = read_llm_events(tmp_path, seats=["Alice"])
    snapshots = [{"seq": i} for i in range(1, 5)]
    cancelled = seat_cancellations(tmp_path, ["Alice"], events)
    assert cancelled == [("Alice", 1)]
    for source in [cancelled, None]:
        decisions = build_decisions(snapshots, [], events, HARNESS_EPOCH, cancellations=source)
        assert [d.cast_rolled_back for d in decisions] == [True, False, False]
    # A second cancellation on the same sequence can arrive on a later poll.
    _write(tmp_path / "seat-0.jsonl", {"ts": "2026-01-01T08:00:05.0005Z", "method": "SPELL_CANCELLED"})
    later = seat_cancellations(tmp_path, ["Alice"], events)
    assert later == [("Alice", 4)]
    decisions = build_decisions(snapshots, [], events, HARNESS_EPOCH, cancellations=later)
    assert [d.cast_rolled_back for d in decisions] == [False, False, True]

    # The same tap can instead be an independent activation at priority.
    # Its own failed mana plan must not invalidate an earlier spell.
    calls[1] = _call(
        2, 2, tool="choose_action", args={"choice": "p1"}, result={**picked, **prompt(2, "activate", "p2")}
    )
    calls[2] = _call(
        3,
        3,
        tool="choose_action",
        args={"choice": "p2", "mana_plan": "p9"},
        result={**picked, **prompt(3, "cast", "p3")},
    )
    _write(tmp_path / "seat-0-mcp.jsonl", *calls)
    _write(tmp_path / "seat-0.jsonl", {"ts": "2026-01-01T08:00:03.0005Z", "method": "SPELL_CANCELLED"})
    events, *_ = read_llm_events(tmp_path, seats=["Alice"])
    during_activation = seat_cancellations(tmp_path, ["Alice"], events)
    assert during_activation == [("Alice", 2)]
    for source in [during_activation, None]:
        decisions = build_decisions(snapshots, [], events, HARNESS_EPOCH, cancellations=source)
        assert [d.cast_rolled_back for d in decisions] == [False, False, False]

"""Codex seat and analysis events, without a user login, inference or a game service."""

import json
import subprocess
from pathlib import Path

import pytest

from magebench.cli.analysis import codex_decision
from magebench.game.agent_trace import external_trace
from magebench.orchestration.batch_coordination import GameSession
from magebench.orchestration.config import Config, PilotPlayer
from magebench.orchestration.game_finalization import print_game_summary, print_run_cost_summary, write_game_meta
from magebench.pilot.codex import CODEX_VERSION, CodexRoute, command, consume

CHATGPT = CodexRoute("chatgpt", "openai/gpt-6.3-astra", "medium")
OPENROUTER = CodexRoute("openrouter", "openai/gpt-5.5", "low")
GAME = Path("configs/jumpstart-codex.json")
ENDPOINT = "http://127.0.0.1:1234/mcp/private-seat"
START = [{"type": "thread.started", "thread_id": "local-session"}, {"type": "turn.started"}]
FINISH = {
    "type": "turn.completed",
    "usage": {
        "input_tokens": 42,
        "cached_input_tokens": 7,
        "output_tokens": 15,
        "reasoning_output_tokens": 3,
    },
}
CALL = {"type": "mcp_tool_call", "server": "game", "tool": "pass_priority", "arguments": {}, "id": "item_3"}
PLAY = [
    *START,
    {"type": "item.completed", "item": {"type": "reasoning", "text": "Pass here."}},
    {"type": "item.started", "item": CALL},
    {
        "type": "item.completed",
        "item": {
            **CALL,
            "status": "completed",
            "error": None,
            "result": {"structured_content": {"game_over": True}},
        },
    },
    {"type": "item.completed", "item": {"type": "agent_message", "text": "Done."}},
    FINISH,
]
VERDICT = {
    "severity": "minor",
    "description": "Skipped a free attack.",
    "action_taken": "Passed.",
    "better_line": "Attack for two.",
}


@pytest.fixture
def login(tmp_path, monkeypatch):
    home = tmp_path / "account"
    home.mkdir()
    (home / "auth.json").write_text("file-login")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("OPENROUTER_API_KEY", "router-only")
    monkeypatch.setenv("OPENAI_API_KEY", "never")
    monkeypatch.setenv("CODEX_API_KEY", "never")
    monkeypatch.setenv("MAGEBENCH_SEAT_ENDPOINT", ENDPOINT)

    def inspect_cli(args, *, env, **_kwargs):
        assert set(env) == {"HOME", "CODEX_HOME", "PATH"} and env["HOME"] == env["CODEX_HOME"]
        if args[1:] == ["--version"]:
            return f"codex-cli {CODEX_VERSION}"
        assert args[1:] == ["debug", "models", "--bundled"]
        levels = [{"effort": "low"}, {"effort": "medium"}]
        return json.dumps(
            {
                "models": [
                    {"slug": "gpt-5.5", "supported_reasoning_levels": levels, "context_window": 123},
                    {
                        "slug": "gpt-6.3-astra",
                        "supported_reasoning_levels": levels,
                        "context_window": 456,
                        "tool_mode": "code_mode_only",
                        "node_repl_disabled": False,
                    },
                ]
            }
        )

    monkeypatch.setattr(subprocess, "check_output", inspect_cli)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 0, stdout="", stderr="WARNING: no PATH aliases\nLogged in using ChatGPT\n"
        ),
    )
    return home


@pytest.mark.parametrize("route", [CHATGPT, OPENROUTER])
def test_codex_invocation_and_trace(route, tmp_path, login):
    argv, env = command(route, tmp_path, ["pass_priority", "choose_action"])
    assert argv[1:3] == ["app-server", "--stdio"]
    disabled = {argv[i + 1] for i, arg in enumerate(argv) if arg == "--disable"}
    assert ("concurrent_reasoning_summaries" in disabled) == (route == CHATGPT)
    assert "multi_agent" in disabled and "memories" in disabled
    assert 'web_search="disabled"' in argv
    assert "shell_tool" in argv and "view_image" in argv
    assert env["MAGEBENCH_SEAT_ENDPOINT"] == ENDPOINT
    assert "never" not in env.values()
    assert ENDPOINT not in str(argv) and "router-only" not in str(argv)
    catalog = tmp_path / "catalog.json"
    assert f"model_catalog_json={json.dumps(str(catalog))}" in argv
    (model,) = json.loads(catalog.read_text())["models"]
    assert model["slug"] == route.model_id
    assert model["context_window"] == (456 if route == CHATGPT else 123)
    assert model["tool_mode"] is None and model["node_repl_disabled"] is True
    assert model["apply_patch_tool_type"] is None and model["supports_search_tool"] is False
    if route == CHATGPT:
        assert env["CODEX_HOME"] == str(tmp_path)
        assert (tmp_path / "auth.json").readlink() == login / "auth.json"
        assert "OPENROUTER_API_KEY" not in env
        assert 'forced_login_method="chatgpt"' in argv
        assert "openrouter" not in str(argv)
    else:
        assert env["CODEX_HOME"] == str(tmp_path)
        assert env["OPENROUTER_API_KEY"] == "router-only"
        assert 'wire_api="responses"' in str(argv) and "https://openrouter.ai/api/v1" in str(argv)
        assert not (tmp_path / "auth.json").exists()
    with external_trace(tmp_path, "Codex", (ENDPOINT,)) as capture:
        assert consume(PLAY, ["pass_priority"], capture) == "Done."
    events = [json.loads(line) for line in (tmp_path / "Codex_llm.jsonl").read_text().splitlines()]
    assert {event["player"] for event in events} == {"Codex"}
    assert events[0]["reasoning_summary"] == "Pass here."
    assert [e["usage"] for e in events if "usage" in e] == [
        {"prompt_tokens": 42, "cached_tokens": 7, "completion_tokens": 15, "reasoning_tokens": 3}
    ]
    assert all("cost_usd" not in event for event in events)


def test_reasoning_tokens_do_not_imply_recorded_summary(tmp_path):
    # The live CLI sent public messages and tool calls but no reasoning items.
    play = [*START, *PLAY[3:]]
    with external_trace(tmp_path, "Codex", ()) as capture:
        consume(play, ["pass_priority"], capture)
    records = [json.loads(line)["record"] for line in (tmp_path / "Codex_llm_trace.jsonl").read_text().splitlines()]
    assert records[0]["native"]["items"] == []
    assert records[-1]["public"]["assistant_text"] == "Done."
    assert records[-1]["public"]["usage"]["reasoning_tokens"] == 3
    assert all("reasoning_summary" not in record["public"] for record in records)


@pytest.mark.usefixtures("login")
def test_reject_missing_metadata(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="bundled model metadata"):
        command(CodexRoute("openrouter", OPENROUTER.model, "high"), tmp_path, None)
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda args, **_: f"codex-cli {CODEX_VERSION}" if "--version" in args else '{"models":[]}',
    )
    with pytest.raises(ValueError, match="bundled model metadata"):
        command(CHATGPT, tmp_path, None)


def test_reject_runtime_metadata_warning():
    item = {"type": "error", "severity": "warning", "message": "Model metadata for private-text not found"}
    events = [START[0], {"type": "item.completed", "item": item}, *PLAY[1:]]
    with pytest.raises(RuntimeError, match="no metadata") as exc:
        consume(events, ["pass_priority"], None)
    assert "private-text" not in str(exc.value)


def test_require_file_login_for_app_server(tmp_path, login):
    (login / "auth.json").unlink()
    with pytest.raises(ValueError, match="file-based ChatGPT"):
        command(CHATGPT, tmp_path, ["pass_priority", "choose_action"])


def test_existing_host_login(tmp_path, monkeypatch, login):
    monkeypatch.delenv("CODEX_HOME")
    monkeypatch.setenv("HOME", str(login))
    home = login / ".codex"
    home.mkdir()
    (home / "auth.json").write_text("file-login")
    (home / "config.toml").write_text('model_provider="openrouter"')
    seen = []

    def check_status(args, *, env, **_kwargs):
        assert args[1:] == ["login", "status"]
        seen.append(env.copy())
        return subprocess.CompletedProcess(
            args, 0, stdout="", stderr="WARNING: no PATH aliases\nLogged in using ChatGPT\n"
        )

    monkeypatch.setattr(subprocess, "run", check_status)
    args, env = command(CHATGPT, tmp_path, ["pass_priority", "choose_action"])
    assert seen == [{"CODEX_HOME": str(tmp_path), "HOME": str(tmp_path), "PATH": env["PATH"]}]
    assert env == {**seen[0], "MAGEBENCH_SEAT_ENDPOINT": ENDPOINT}
    assert not (tmp_path / "config.toml").exists() and "project_doc_max_bytes=0" in args
    assert "skip_host_skill_discovery" in args and "hooks" in args
    assert "openrouter" not in str(args) and "router-only" not in str(env)
    assert set(home.iterdir()) == {home / "config.toml", home / "auth.json"}


@pytest.mark.usefixtures("login")
def test_refuse_missing_or_wrong_account(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        command(OPENROUTER, tmp_path, None)
    monkeypatch.setenv("OPENROUTER_API_KEY", "unused")
    for code, line in [(0, "Logged in using an API key"), (1, "Not logged in")]:
        monkeypatch.setattr(
            subprocess, "run", lambda *_, c=code, s=line, **_kw: subprocess.CompletedProcess([], c, "", s)
        )
        with pytest.raises(ValueError, match="codex login"):
            command(CHATGPT, tmp_path, None)
    monkeypatch.setenv("CODEX_HOME", "relative")
    with pytest.raises(ValueError, match="absolute"):
        command(CHATGPT, tmp_path, None)
    monkeypatch.setattr(subprocess, "check_output", lambda *_args, **_kwargs: "codex-cli 0.1")
    with pytest.raises(ValueError, match="Expected codex-cli"):
        command(OPENROUTER, tmp_path, None)


@pytest.mark.parametrize(
    ("events", "error"),
    [
        (START, "exited"),
        (PLAY[:3] + PLAY[-2:], "exited"),
        ([*START, {"type": "turn.failed", "error": {"message": "Usage limit reached. private-text"}}], "quota"),
        ([*START, {"type": "error", "message": "unauthorized private-text"}], "inference failed"),
        ([*START, {"type": "item.started", "item": {**CALL, "server": "other"}}], "Unexpected Codex tool"),
        ([*START, {"type": "item.started", "item": {"type": "command_execution"}}], "Unexpected Codex item"),
    ],
)
def test_stop_on_incomplete_or_failed_stream(events, error):
    with pytest.raises((ValueError, RuntimeError), match=error) as exc:
        consume(events, ["pass_priority"], None)
    assert "private-text" not in str(exc.value)


@pytest.mark.parametrize("route", [CHATGPT, OPENROUTER])
def test_meta_records_actual_route(tmp_path, project_root, route):
    config = json.loads(GAME.read_text())
    config["players"][0]["route"] = route.name
    config["players"][0]["model"] = route.model
    config["players"][0]["reasoningEffort"] = route.effort
    for player in config["players"]:
        player["deck"] = "tests/decks/goblins_lightning.dck"
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    game = Config(config_file=path)
    game.load_config()
    write_game_meta(tmp_path, game, project_root)
    agent, cpu = json.loads((tmp_path / "game_meta.json").read_text())["players"]
    assert agent["type"] == "external" and agent["harness"]["name"] == "codex"
    assert agent["model"] == route.model
    assert agent["harness"]["version"] == CODEX_VERSION
    assert agent["inference"] == (
        {"provider": "openai", "billing": "subscription"}
        if route == CHATGPT
        else {"provider": "openrouter", "billing": "api"}
    )
    assert "inference" not in cpu


@pytest.mark.parametrize(
    "edit",
    [
        {"command": ["sh"]},
        {"route": "automatic"},
        {"route": "openrouter"},
        {"reasoningEffort": "bogus"},
        {"model": "other"},
        {"provider": "openai"},
    ],
)
def test_invalid_codex_config(tmp_path, edit):
    config = json.loads(GAME.read_text())
    config["players"][0].update(edit)
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match=r"Codex requires|Expected chatgpt"):
        Config(config_file=path).load_config()


def test_analysis_no_game_access(tmp_path, login, monkeypatch):
    argv, env = command(CHATGPT, tmp_path, None)
    assert "MAGEBENCH_SEAT_ENDPOINT" not in env and "mcp_servers" not in str(argv)
    assert login.is_dir()
    assert argv[1:3] == ["exec", "--json"] and "--ephemeral" in argv and "--ignore-user-config" in argv
    with pytest.raises(ValueError, match="Unexpected Codex tool"):
        consume(PLAY, None, None)

    def respond(route, prompt, *, schema):
        assert route == OPENROUTER and "sample board" in prompt
        assert schema["required"] == ["annotation"]
        return json.dumps({"annotation": VERDICT})

    monkeypatch.setattr(codex_decision, "execute", respond)
    assert codex_decision.analyze(OPENROUTER, "sample board") == VERDICT
    for result in ["null", "{}", '{"annotation":{"severity":"minor"}}']:
        monkeypatch.setattr(codex_decision, "execute", lambda *_, text=result, **_kw: text)
        with pytest.raises(ValueError, match="Codex annotation"):
            codex_decision.analyze(CHATGPT, "sample board")


def test_cli_pin_matches_package():
    assert json.loads(Path("agents/codex/package.json").read_text())["dependencies"]["@openai/codex"] == CODEX_VERSION


def test_subscription_summary_separates_unknown_cost_from_recorded_charges(tmp_path, caplog):
    config = Config(config_file=GAME)
    config.load_config()
    session = GameSession(0, tmp_path, config)
    (tmp_path / "server_game_events.jsonl").write_text('{"type":"game_end","winner":"Codex"}\n')
    (tmp_path / "seat-0-mcp.jsonl").write_text('{"player":"Codex"}\n')
    with caplog.at_level("INFO"):
        costs = print_game_summary(tmp_path, "Codex", config)
        assert costs.unpriced_players == ("Codex",)
        assert costs.reported_usd == {}
        print_run_cost_summary([session], {0: costs}, {0: 0.0})
        assert "no dollar receipt" in caplog.text and "$0.0000" not in caplog.text

        no_receipts = costs
        config.pilot_players.append(PilotPlayer("Pilot"))
        for charge in (0.0, 0.25):
            (tmp_path / "Pilot_cost.json").write_text(json.dumps({"cost_usd": charge}))
            costs = print_game_summary(tmp_path, "Codex", config)
            assert costs.reported_usd == {"Pilot": charge}
            assert costs.unpriced_players == ("Codex",)
            caplog.clear()
            print_run_cost_summary([session], {0: costs}, {0: 0.0})
            assert "no dollar receipt (Codex)" in caplog.text and f"${charge:.4f}" in caplog.text

        (tmp_path / "Codex_cost.json").write_text('{"cost_usd":0.0}')
        costs = print_game_summary(tmp_path, "Codex", config)
        assert costs.unpriced_players == ()
        assert costs.reported_usd == {"Codex": 0.0, "Pilot": 0.25}

        caplog.clear()
        other = GameSession(1, tmp_path / "paid", config)
        print_run_cost_summary([session, other], {0: no_receipts, 1: costs}, {0: 0.0, 1: 0.0})
        first, second = caplog.text.split("paid:")
        assert "Unpriced: Codex" in first and "$0.0000" not in first
        assert "Reported game charges: $0.2500" in second


def test_no_automatic_publication(tmp_path):
    source = json.loads(GAME.read_text())
    source["skipPostGamePrompts"] = False
    path = tmp_path / "public.json"
    path.write_text(json.dumps(source))
    with pytest.raises(ValueError, match="skipPostGamePrompts"):
        Config(config_file=path).load_config()

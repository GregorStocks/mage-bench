"""Shared fixtures and hooks for Python tests."""

import dataclasses
import gzip
import json
import os
import re
import uuid
from collections.abc import Generator, Iterator, Mapping
from contextlib import ExitStack
from functools import partial
from pathlib import Path

import fastjsonschema
import pytest

from magebench.common.json5_utils import loads_json5
from magebench.orchestration.game_service import GameService, start_game_service
from tests.golden_fail_fast import GoldenFailureGate
from tests.golden_helpers import (
    DECK_GOBLINS,
    DECK_RED_STOMPY,
    REPO_ROOT,
    collect_worker_measurements,
    get_all_timings,
    get_rss_snapshots,
    print_rss_summary,
    print_timing_summary,
    record_rss_snapshot,
    run_golden_scenario,
    timed_phase,
)
from tests.golden_test_identities import (
    GoldenTestIdentity,
    get_golden_test_identity,
    validate_golden_test_identities,
)

_SET_CODE_RE = re.compile(r"\[([A-Z0-9]+):")
_GOLDEN_FAILURE_GATE_KEY: pytest.StashKey[GoldenFailureGate] = pytest.StashKey()
_GAME_SERVICE: pytest.StashKey[GameService] = pytest.StashKey()

# Tests must never depend on live Scryfall responses (token searches order by
# release date, so a new printing would change golden exports). Point the
# scryfall module at the repo-committed fixture and forbid network fetches; a
# cache miss raises with instructions for extending the fixture.
_SCRYFALL_FIXTURE = Path(__file__).parent / "golden" / "scryfall-cache.json"
assert _SCRYFALL_FIXTURE.exists(), f"Missing scryfall fixture: {_SCRYFALL_FIXTURE}"
os.environ["MAGEBENCH_SCRYFALL_CACHE"] = str(_SCRYFALL_FIXTURE)
os.environ.setdefault("MAGEBENCH_SCRYFALL_OFFLINE", "1")


def extract_golden_set_codes(project_root: Path) -> str:
    """Extract set codes from all golden test deck files, returned as comma-separated string."""
    codes: set[str] = set()
    # Custom test decks
    for dck in (project_root / "tests" / "decks").glob("*.dck"):
        for match in _SET_CODE_RE.finditer(dck.read_text()):
            codes.add(match.group(1))
    # Legacy sample decks used by golden tests
    for legacy_path in [DECK_RED_STOMPY, DECK_GOBLINS]:
        path = project_root / legacy_path
        if path.exists():
            for match in _SET_CODE_RE.finditer(path.read_text()):
                codes.add(match.group(1))
    return ",".join(sorted(codes))


@pytest.fixture(scope="session")
def project_root():
    """Project root directory."""
    return Path(__file__).resolve().parent.parent


def pytest_sessionstart(session: pytest.Session) -> None:
    """Start one pool on the controller before xdist creates any workers."""
    config = session.config
    if not os.environ.get("GOLDEN_INTEGRATION") or config.option.collectonly:
        return
    if hasattr(config, "workerinput"):
        config.stash[_GAME_SERVICE] = GameService(**config.workerinput["game_service"])
        return

    # xdist expands -n (including auto) into one transport per worker. Serial runs use one table.
    tables = max(1, len(config.option.tx))
    with ExitStack() as cleanup:
        with timed_phase("session", "service_startup"):
            service = cleanup.enter_context(
                start_game_service(
                    REPO_ROOT,
                    tables=tables,
                    agents_per_table=2,
                    allowed_sets=extract_golden_set_codes(REPO_ROOT),
                    run_dir=REPO_ROOT / "tmp" / f"golden-{uuid.uuid4().hex}",
                )
            )
        record_rss_snapshot("service_ready", {"service": service.pid})
        config.stash[_GAME_SERVICE] = service
        config.add_cleanup(cleanup.pop_all().close)


def pytest_configure_node(node) -> None:
    if _GAME_SERVICE in node.config.stash:
        node.workerinput["game_service"] = dataclasses.asdict(node.config.stash[_GAME_SERVICE])


@pytest.fixture(scope="session")
def game_service(pytestconfig: pytest.Config) -> GameService:
    return pytestconfig.stash[_GAME_SERVICE]


@pytest.fixture
def play_golden(game_service: GameService, request: pytest.FixtureRequest, tmp_path: Path):
    """Bind names and the output directory to this case, independent of the assigned table."""
    identity = get_golden_test_identity(request.node.obj)
    assert identity is not None, f"{request.node.nodeid} is missing @golden_test(...)"
    return partial(run_golden_scenario, game_service, identity, game_dir=tmp_path / identity.case_id)


# ---------------------------------------------------------------------------
# Session-scoped fixtures for game export tests (shared across test files)
# ---------------------------------------------------------------------------


def _glob_game_files() -> list[Path]:
    """Find all game export files, preferring .json5.gz over .json5."""
    games_dir = Path(__file__).resolve().parent.parent / "website" / "public" / "games"
    gz_files = set(games_dir.glob("game_*.json5.gz"))
    gz_stems = {p.name.removesuffix(".gz") for p in gz_files}
    json_files = [p for p in games_dir.glob("game_*.json5") if p.name not in gz_stems]
    return sorted(gz_files | set(json_files))


def _load_game(path: Path) -> dict:
    if path.suffix == ".gz":
        with gzip.open(path, "rt") as f:
            return loads_json5(f.read())
    return loads_json5(path.read_text())


class _LazyGameData(Mapping[Path, dict]):
    """Mapping that loads game JSON lazily on first access per key.

    Keys are populated eagerly (all game file paths), but values are only
    parsed from disk when first accessed.  This avoids the ~11s upfront cost
    of loading all 298 exports when only a few are actually needed.
    """

    def __init__(self, paths: list[Path]):
        self._paths = paths
        self._path_set = frozenset(paths)
        self._data: dict[Path, dict] = {}

    def __getitem__(self, key: Path) -> dict:
        if key not in self._data:
            if key not in self._path_set:
                raise KeyError(key)
            self._data[key] = _load_game(key)
        return self._data[key]

    def __iter__(self) -> Iterator[Path]:
        return iter(self._paths)

    def __len__(self) -> int:
        return len(self._paths)


@pytest.fixture(scope="session")
def all_games_data() -> Mapping[Path, dict]:
    """Lazy-loading map of game export files, parsed on first access."""
    return _LazyGameData(_glob_game_files())


@pytest.fixture(scope="session")
def game_export_validator():
    """Per-version compiled game-export JSON Schema validators keyed by version number."""
    schema_dir = Path(__file__).resolve().parent.parent / "src" / "magebench" / "game"
    validators = {}
    for path in sorted(schema_dir.glob("game-export-v*.schema.json")):
        schema = json.loads(path.read_text())
        version = schema["properties"]["version"]["const"]
        validators[version] = fastjsonschema.compile(schema)
    assert validators, "No game-export schemas found"
    return validators


def _golden_failure_gate(config: pytest.Config) -> GoldenFailureGate:
    gate = config.stash.get(_GOLDEN_FAILURE_GATE_KEY, None)
    if gate is not None:
        return gate
    gate = GoldenFailureGate()
    config.stash[_GOLDEN_FAILURE_GATE_KEY] = gate
    return gate


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    _ = config
    golden_cases: list[tuple[str, GoldenTestIdentity | None]] = []
    for item in items:
        if item.get_closest_marker("golden") is None:
            continue
        # Some integration tests run Docker with scripted peers and never request game_service.
        if not os.environ.get("GOLDEN_INTEGRATION"):
            item.add_marker(pytest.mark.skip(reason="Golden integration tests: run with 'make test-golden'"))
        golden_cases.append((item.nodeid, get_golden_test_identity(getattr(item, "obj", None))))
    validate_golden_test_identities(golden_cases)


def pytest_runtest_setup(item: pytest.Item) -> None:
    reason = _golden_failure_gate(item.config).skip_reason_for(
        item.nodeid,
        is_golden=item.get_closest_marker("golden") is not None,
    )
    if reason is not None:
        pytest.skip(reason)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Generator[None, object, object]:
    _ = call
    report = yield
    if item.get_closest_marker("golden") is None:
        return report
    if report.failed and not getattr(report, "wasxfail", False):
        _golden_failure_gate(item.config).record_failure(item.nodeid, report.when)
    return report


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Report measurements once, including all xdist workers."""
    config = session.config
    if _GAME_SERVICE not in config.stash:
        return
    if hasattr(config, "workeroutput"):
        config.workeroutput["golden_timings"] = [dataclasses.asdict(t) for t in get_all_timings()]
        config.workeroutput["golden_rss"] = [dataclasses.asdict(s) for s in get_rss_snapshots()]
        return
    print_timing_summary()
    print_rss_summary()


def pytest_testnodedown(node, error) -> None:
    if _GAME_SERVICE in node.config.stash and error is None:
        collect_worker_measurements(node.workeroutput["golden_timings"], node.workeroutput["golden_rss"])

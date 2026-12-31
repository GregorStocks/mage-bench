from __future__ import annotations

import pytest

from tests import conftest
from tests.golden_test_identities import (
    GoldenTestIdentity,
    get_golden_test_identity,
    golden_test,
    validate_golden_test_identities,
)


@pytest.mark.parametrize("enabled", [False, True])
def test_golden_without_game_service_requires_opt_in(monkeypatch, request, enabled) -> None:
    if enabled:
        monkeypatch.setenv("GOLDEN_INTEGRATION", "1")
    else:
        monkeypatch.delenv("GOLDEN_INTEGRATION", raising=False)

    @golden_test("scripted_peers")
    def scripted() -> None:
        pass

    item = pytest.Function.from_parent(request.node.parent, name="scripted", callobj=scripted)
    conftest.pytest_collection_modifyitems(request.config, [item])
    assert (item.get_closest_marker("skip") is None) == enabled


def test_golden_test_attaches_identity() -> None:
    @golden_test("initial_decision")
    def sample() -> None:
        pass

    identity = get_golden_test_identity(sample)
    assert identity == GoldenTestIdentity.from_case_id("initial_decision")


def test_identity_derives_stable_distinct_seats() -> None:
    identity = GoldenTestIdentity.from_case_id("mana_drain_fact_or_fiction")

    assert identity.player_a_name != identity.player_b_name
    assert identity.player_a_name == "testp_ad0d"
    assert identity.player_b_name == "oppo_ad0d"
    assert len(identity.player_a_name) <= 14
    assert len(identity.player_b_name) <= 14
    assert identity.player_a_name.replace("_", "").isalnum()


@pytest.mark.parametrize("case_id", ["", "../other", "/absolute", "two/directories"])
def test_case_id_is_a_single_directory_name(case_id: str) -> None:
    with pytest.raises(AssertionError, match="Invalid golden test case id"):
        GoldenTestIdentity.from_case_id(case_id)


def test_validate_golden_test_identities_rejects_missing_identity() -> None:
    with pytest.raises(pytest.UsageError, match="missing @golden_test"):
        validate_golden_test_identities(
            [
                ("tests/test_golden_foo.py::test_foo", None),
            ]
        )


def test_validate_golden_test_identities_rejects_duplicate_case_ids() -> None:
    identity = GoldenTestIdentity.from_case_id("initial_decision")

    with pytest.raises(pytest.UsageError, match="Duplicate golden test identities"):
        validate_golden_test_identities(
            [
                ("tests/test_golden_a.py::test_a", identity),
                ("tests/test_golden_b.py::test_b", identity),
            ]
        )

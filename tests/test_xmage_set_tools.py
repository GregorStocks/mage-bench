"""Check that XMage's offline set tools agree with the vendored card registry."""

import runpy
from pathlib import Path

UTILS = Path(__file__).resolve().parents[1] / "Utils"


def test_nauctis_printings_and_draft_card_identity() -> None:
    printings = runpy.run_path(str(UTILS / "check-set-printings.py"))
    ratings = runpy.run_path(str(UTILS / "gen-draft-rates-17Lands.py"))

    name = printings["set_name_for_code"]("nau")
    set_file = printings["find_set_class"]("NAU", name)
    assert ratings["load_xmage_sets"]()["NAU"] == (name, set_file)

    # The printing audit tracks alternate art separately. Draft ratings group by card name.
    assert printings["read_registrations"](set_file)["abyssal lotus"] >= {"234", "316", "361"}
    assert "Abyssal Lotus" in ratings["load_xmage_set_cards"](set_file)

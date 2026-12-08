import json
from pathlib import Path

from pf_helper.ingest.foundry_lang import load_translations


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _manifest(checkout: Path, *paths: str) -> None:
    languages = [{"lang": "en", "name": p, "path": p} for p in paths]
    _write(checkout / "system.pf2e.json", {"id": "pf2e", "languages": languages})


def test_nested_translations_are_flattened_to_dotted_keys(tmp_path):
    _manifest(tmp_path, "lang/en.json")
    _write(
        tmp_path / "static" / "lang" / "en.json",
        {"PF2E": {"NPC": {"Abilities": {"Glossary": {"AllAroundVision": "<p>Sees all.</p>"}}}}},
    )
    table = load_translations(tmp_path)
    assert table == {"PF2E.NPC.Abilities.Glossary.AllAroundVision": "<p>Sees all.</p>"}


def test_keys_that_already_hold_dots_join_like_any_other(tmp_path):
    # kingmaker-en.json opens with a "PF2E.Kingmaker" key.
    _manifest(tmp_path, "lang/kingmaker-en.json")
    _write(
        tmp_path / "static" / "lang" / "kingmaker-en.json",
        {"PF2E.Kingmaker": {"Army": {"Name": "Army"}}},
    )
    assert load_translations(tmp_path) == {"PF2E.Kingmaker.Army.Name": "Army"}


def test_every_file_the_manifest_lists_is_read_and_later_files_win(tmp_path):
    _manifest(tmp_path, "lang/en.json", "lang/re-en.json")
    _write(tmp_path / "static" / "lang" / "en.json", {"A": {"One": "first", "Two": "kept"}})
    _write(tmp_path / "static" / "lang" / "re-en.json", {"A": {"One": "second"}, "B": "more"})
    assert load_translations(tmp_path) == {"A.One": "second", "A.Two": "kept", "B": "more"}


def test_a_file_the_pathfinder_manifest_does_not_list_is_left_out(tmp_path):
    # The checkout also holds Starfinder overrides of the same keys.
    _manifest(tmp_path, "lang/en.json")
    _write(tmp_path / "static" / "lang" / "en.json", {"PF2E": {"Sickened": "Pathfinder text"}})
    _write(
        tmp_path / "static" / "lang" / "sf2e-overrides-en.json",
        {"PF2E": {"Sickened": "Starfinder text"}},
    )
    assert load_translations(tmp_path) == {"PF2E.Sickened": "Pathfinder text"}


def test_other_languages_in_the_manifest_are_left_out(tmp_path):
    _write(
        tmp_path / "system.pf2e.json",
        {
            "languages": [
                {"lang": "fr", "path": "lang/fr.json"},
                {"lang": "en", "path": "lang/en.json"},
            ]
        },
    )
    _write(tmp_path / "static" / "lang" / "en.json", {"A": "English"})
    _write(tmp_path / "static" / "lang" / "fr.json", {"A": "Français"})
    assert load_translations(tmp_path) == {"A": "English"}


def test_without_a_manifest_the_main_english_file_is_read(tmp_path):
    _write(tmp_path / "static" / "lang" / "en.json", {"A": {"B": "text"}})
    assert load_translations(tmp_path) == {"A.B": "text"}


def test_a_checkout_without_translation_files_gives_an_empty_table(tmp_path):
    (tmp_path / "packs" / "pf2e").mkdir(parents=True)
    assert load_translations(tmp_path) == {}
    assert load_translations(tmp_path / "does-not-exist") == {}


def test_an_unreadable_file_is_skipped_and_the_rest_still_load(tmp_path):
    _manifest(tmp_path, "lang/en.json", "lang/re-en.json", "lang/missing-en.json")
    (tmp_path / "static" / "lang").mkdir(parents=True)
    (tmp_path / "static" / "lang" / "en.json").write_text("{not json", encoding="utf-8")
    _write(tmp_path / "static" / "lang" / "re-en.json", {"A": "ok"})
    assert load_translations(tmp_path) == {"A": "ok"}


def test_a_manifest_path_cannot_leave_the_checkout(tmp_path):
    checkout = tmp_path / "checkout"
    _manifest(checkout, "../../outside.json")
    _write(tmp_path / "outside.json", {"A": "outside"})
    assert load_translations(checkout) == {}


def test_values_that_are_not_text_are_ignored(tmp_path):
    _manifest(tmp_path, "lang/en.json")
    _write(tmp_path / "static" / "lang" / "en.json", {"A": {"N": 3, "L": ["x"], "T": "text"}})
    assert load_translations(tmp_path) == {"A.T": "text"}

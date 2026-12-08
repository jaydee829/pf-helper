import json
from pathlib import Path

import pytest

from pf_helper.ingest.foundry_docs import DocumentNotFound, FoundryDocuments, load_documents


def write_doc(root: Path, pack: str, doc: dict, subdir: str = "") -> None:
    """Write one compendium document under `<root>/pf2e/<pack>/`."""
    folder = root / "pf2e" / pack / subdir
    folder.mkdir(parents=True, exist_ok=True)
    # Real files are named after the document's name; nothing reads the file name.
    (folder / f"{doc['_id']}.json").write_text(json.dumps(doc), encoding="utf-8")


def item(doc_id: str, name: str, html: str, doc_type: str = "action", **system: object) -> dict:
    return {
        "_id": doc_id,
        "name": name,
        "type": doc_type,
        "system": {"description": {"value": html}, **system},
    }


# class-features/thaumaturge/initiate-benefit-bell.json
INITIATE_BELL = item(
    "M0UnQTqofeg1npcl",
    "Initiate Benefit (Bell)",
    "<p>You can use your bell implement to create three different kinds of music. You gain "
    "the @UUID[Compendium.pf2e.actionspf2e.Item.Ring Bell] activity.</p>",
    "feat",
    category="classfeature",
    level={"value": 1},
    prerequisites={"value": []},
    traits={"rarity": "common", "value": ["thaumaturge"]},
)


def test_document_is_found_by_id_in_a_nested_folder(tmp_path):
    write_doc(tmp_path, "class-features", INITIATE_BELL, subdir="thaumaturge")
    documents = FoundryDocuments(tmp_path / "pf2e")
    found = documents.find("Compendium.pf2e.class-features.Item.M0UnQTqofeg1npcl")
    assert found.name == "Initiate Benefit (Bell)"
    assert found.embed_html({}).startswith("<p>You can use your bell implement")


def test_pack_ids_are_mapped_to_directories(tmp_path):
    # The manifest calls the pack `classfeatures`; the checkout keeps it in `class-features`.
    write_doc(tmp_path, "class-features", INITIATE_BELL)
    documents = FoundryDocuments(tmp_path / "pf2e", {"classfeatures": "class-features"})
    assert documents.find("Compendium.pf2e.classfeatures.Item.M0UnQTqofeg1npcl").name == (
        "Initiate Benefit (Bell)"
    )


def test_document_is_found_by_name_and_without_a_type_segment(tmp_path):
    write_doc(tmp_path, "actions", item("ZL5o9c4jV5fRwTGR", "Break Free", "<p>Escape.</p>"))
    documents = FoundryDocuments(tmp_path / "pf2e")
    assert documents.find("Compendium.pf2e.actions.Item.Break Free").name == "Break Free"
    assert documents.find("Compendium.pf2e.actions.ZL5o9c4jV5fRwTGR").name == "Break Free"


def test_name_with_a_dot_is_found(tmp_path):
    write_doc(tmp_path, "actions", item("aaaaaaaaaaaaaaaa", "Mr. Fix It", "<p>Fixes.</p>"))
    documents = FoundryDocuments(tmp_path / "pf2e")
    assert documents.find("Compendium.pf2e.actions.Item.Mr. Fix It").name == "Mr. Fix It"


def test_same_id_in_two_packs_stays_apart(tmp_path):
    # equipment/bands-of-imprisonment.json and its class feature are different
    # documents; 116 ids in the real compendium are used by more than one pack.
    write_doc(tmp_path, "actions", item("samesamesamesame", "One", "<p>1</p>"))
    write_doc(tmp_path, "equipment", item("samesamesamesame", "Two", "<p>2</p>", "equipment"))
    documents = FoundryDocuments(tmp_path / "pf2e")
    assert documents.find("Compendium.pf2e.actions.Item.samesamesamesame").name == "One"
    assert documents.find("Compendium.pf2e.equipment.Item.samesamesamesame").name == "Two"


def test_journal_page_is_found_inside_its_entry(tmp_path):
    # ancestries/kholo.json links to its page of journals/ancestries.json
    journal = {
        "_id": "45SK8rdbbxvEHfMn",
        "name": "Ancestries",
        "pages": [
            {
                "_id": "xBV8oGvecw7abZxc",
                "name": "Kholo",
                "type": "text",
                "text": {"content": "<p>Kholo are practical hunters.</p>"},
            }
        ],
    }
    write_doc(tmp_path, "journals", journal)
    documents = FoundryDocuments(tmp_path / "pf2e")
    page = documents.find(
        "Compendium.pf2e.journals.JournalEntry.45SK8rdbbxvEHfMn.JournalEntryPage.xBV8oGvecw7abZxc"
    )
    assert page.name == "Kholo"
    assert page.embed_html({}) == "<p>Kholo are practical hunters.</p>"
    entry = documents.find("Compendium.pf2e.journals.JournalEntry.45SK8rdbbxvEHfMn")
    assert entry.name == "Ancestries"
    assert "Kholo are practical hunters." in entry.embed_html({})


def test_item_on_an_actor_is_not_kept(tmp_path):
    # Nothing in the compendium embeds one, and keeping them would hold every
    # creature's abilities in memory for the length of a build.
    actor = {
        "_id": "actoractoractor1",
        "name": "Beast",
        "type": "npc",
        "items": [item("itemitemitemitem", "Bite", "<p>Chomp.</p>", "melee")],
    }
    write_doc(tmp_path, "bestiary", actor)
    documents = FoundryDocuments(tmp_path / "pf2e")
    assert documents.find("Compendium.pf2e.bestiary.Actor.actoractoractor1").name == "Beast"
    with pytest.raises(DocumentNotFound):
        documents.find("Compendium.pf2e.bestiary.Actor.actoractoractor1.Item.itemitemitemitem")


@pytest.mark.parametrize(
    ("uuid", "reason"),
    [
        ("Compendium.pf2e.actions.Item.nosuchnosuchnosu", "no such document in pack actions"),
        ("Compendium.pf2e.nowhere.Item.ZL5o9c4jV5fRwTGR", "no pack named nowhere"),
        ("Compendium.sf2e.actions.Item.ZL5o9c4jV5fRwTGR", "not a pf2e compendium document"),
        ("Actor.ZL5o9c4jV5fRwTGR", "not a pf2e compendium document"),
        ("Compendium.pf2e.actions", "not a pf2e compendium document"),
        ("Compendium.pf2e.a/b.Item.x", "no pack named a/b"),
        ("", "not a pf2e compendium document"),
    ],
)
def test_what_cannot_be_found_says_why(tmp_path, uuid, reason):
    write_doc(tmp_path, "actions", item("ZL5o9c4jV5fRwTGR", "Break Free", "<p>Escape.</p>"))
    documents = FoundryDocuments(tmp_path / "pf2e")
    with pytest.raises(DocumentNotFound) as caught:
        documents.find(uuid)
    assert str(caught.value) == reason


def test_pack_directory_cannot_leave_the_packs_tree(tmp_path):
    write_doc(tmp_path, "actions", item("ZL5o9c4jV5fRwTGR", "Break Free", "<p>Escape.</p>"))
    (tmp_path / "pf2e" / "inner").mkdir()
    documents = FoundryDocuments(tmp_path / "pf2e" / "inner", {"up": "../actions"})
    with pytest.raises(DocumentNotFound):
        documents.find("Compendium.pf2e.up.Item.ZL5o9c4jV5fRwTGR")


def test_unreadable_files_in_a_pack_are_passed_over(tmp_path):
    write_doc(tmp_path, "actions", item("ZL5o9c4jV5fRwTGR", "Break Free", "<p>Escape.</p>"))
    pack = tmp_path / "pf2e" / "actions"
    (pack / "broken.json").write_text("{not json", encoding="utf-8")
    (pack / "_folders.json").write_text("[]", encoding="utf-8")
    (pack / "list.json").write_text('[{"_id": "x"}]', encoding="utf-8")
    (pack / "nameless.json").write_text('{"_id": 5, "system": "odd"}', encoding="utf-8")
    documents = FoundryDocuments(tmp_path / "pf2e")
    assert documents.find("Compendium.pf2e.actions.Item.ZL5o9c4jV5fRwTGR").name == "Break Free"


# --- What Foundry puts around an embedded feat (item/feat/document.ts) ---

REACTIVE_SHIELD = item(
    "w8Ycgeq2zfyshtoS",
    "Reactive Shield",
    "<p>You can snap your shield into place just as you would take a blow.</p>"
    "<p>@UUID[Compendium.pf2e.journals.JournalEntry.x.JournalEntryPage.y]{Fighter}</p>",
    "feat",
    category="class",
    level={"value": 1},
    prerequisites={"value": [{"value": "trained in Athletics"}, {"value": "a shield"}]},
    traits={"rarity": "uncommon", "value": ["fighter"]},
    publication={"title": "Pathfinder Player Core"},
)


def _feat(tmp_path: Path, doc: dict):
    write_doc(tmp_path, "feats", doc)
    return FoundryDocuments(tmp_path / "pf2e").find(f"Compendium.pf2e.feats.Item.{doc['_id']}")


def test_embedded_feat_always_states_its_prerequisites(tmp_path):
    html = _feat(tmp_path, REACTIVE_SHIELD).embed_html({})
    assert html.startswith(
        "<p><strong>Prerequisites</strong> trained in Athletics, a shield</p><hr><p>You can snap"
    )
    assert "Reactive Shield" not in html
    assert "Source" not in html


def test_embedded_feat_options_add_header_traits_and_source(tmp_path):
    options = {"header": True, "traits": True, "publication": True, "journalLink": False}
    html = _feat(tmp_path, REACTIVE_SHIELD).embed_html(options)
    assert html == (
        "<h2>Reactive Shield (Feat 1)</h2>"
        "<p><strong>Traits</strong> uncommon, fighter</p>"
        "<p><strong>Prerequisites</strong> trained in Athletics, a shield</p><hr>"
        "<p>You can snap your shield into place just as you would take a blow.</p>"
        "<p>Source: Pathfinder Player Core</p>"
    )


def test_embedded_class_feature_header_gives_its_level(tmp_path):
    html = _feat(tmp_path, INITIATE_BELL).embed_html({"header": True, "traits": True})
    assert html.startswith(
        "<h2>Initiate Benefit (Bell) (Level 1)</h2><p><strong>Traits</strong> thaumaturge</p><p>You"
    )


def test_embedded_feat_name_is_escaped(tmp_path):
    doc = item("bbbbbbbbbbbbbbbb", "Cut & <Run>", "<p>Go.</p>", "feat", level={"value": 2})
    assert (
        _feat(tmp_path, doc)
        .embed_html({"header": True})
        .startswith("<h2>Cut &amp; &lt;Run&gt; (Level 2)</h2>")
    )


# --- Reading the pack list of a checkout ---


def test_load_documents_reads_pack_directories_from_the_manifest(tmp_path):
    manifest = {
        "packs": [
            {"name": "classfeatures", "path": "packs/class-features"},
            {"name": "escape", "path": "../../outside"},
            {"name": 7},
            "junk",
        ]
    }
    (tmp_path / "system.pf2e.json").write_text(json.dumps(manifest), encoding="utf-8")
    write_doc(tmp_path / "packs", "class-features", INITIATE_BELL)
    write_doc(tmp_path / "packs", "actions", item("ZL5o9c4jV5fRwTGR", "Break Free", "<p>x</p>"))
    documents = load_documents(tmp_path)
    assert documents.find("Compendium.pf2e.classfeatures.Item.M0UnQTqofeg1npcl").name == (
        "Initiate Benefit (Bell)"
    )
    # A pack the manifest does not rename is found under its own name.
    assert documents.find("Compendium.pf2e.actions.Item.Break Free").name == "Break Free"


def test_load_documents_without_a_manifest_still_finds_packs_by_directory(tmp_path):
    write_doc(tmp_path / "packs", "actions", item("ZL5o9c4jV5fRwTGR", "Break Free", "<p>x</p>"))
    assert load_documents(tmp_path).find("Compendium.pf2e.actions.Item.Break Free").name == (
        "Break Free"
    )
    (tmp_path / "system.pf2e.json").write_text("[1, 2", encoding="utf-8")
    assert load_documents(tmp_path).find("Compendium.pf2e.actions.Item.Break Free").name == (
        "Break Free"
    )


# --- Documents handed over by whoever has already read the file ---


def _count_reads(monkeypatch) -> list[Path]:
    reads: list[Path] = []
    original = Path.read_text

    def counting(self, *args, **kwargs):
        reads.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)
    return reads


def test_a_document_that_was_handed_over_is_not_read_again(tmp_path, monkeypatch):
    doc = item("ZL5o9c4jV5fRwTGR", "Break Free", "<p>Escape.</p>")
    write_doc(tmp_path, "actions", doc)
    documents = FoundryDocuments(tmp_path / "pf2e")
    documents.add(tmp_path / "pf2e" / "actions" / "ZL5o9c4jV5fRwTGR.json", doc)
    reads = _count_reads(monkeypatch)
    assert documents.find("Compendium.pf2e.actions.Item.ZL5o9c4jV5fRwTGR").name == "Break Free"
    assert documents.find("Compendium.pf2e.actions.Item.Break Free").name == "Break Free"
    assert reads == []


def test_the_rest_of_a_pack_is_read_when_something_in_it_is_asked_for(tmp_path, monkeypatch):
    first = item("aaaaaaaaaaaaaaa1", "First", "<p>1</p>")
    write_doc(tmp_path, "actions", first)
    write_doc(tmp_path, "actions", item("bbbbbbbbbbbbbbb2", "Second", "<p>2</p>"), subdir="deep")
    documents = FoundryDocuments(tmp_path / "pf2e")
    documents.add(tmp_path / "pf2e" / "actions" / "aaaaaaaaaaaaaaa1.json", first)
    reads = _count_reads(monkeypatch)
    assert documents.find("Compendium.pf2e.actions.Item.bbbbbbbbbbbbbbb2").name == "Second"
    assert documents.find("Compendium.pf2e.actions.Item.aaaaaaaaaaaaaaa1").name == "First"
    assert [path.name for path in reads] == ["bbbbbbbbbbbbbbb2.json"]
    # Handing over a file the lookup has read itself changes nothing.
    documents.add(tmp_path / "pf2e" / "actions" / "deep" / "bbbbbbbbbbbbbbb2.json", {"name": "X"})
    assert documents.find("Compendium.pf2e.actions.Item.bbbbbbbbbbbbbbb2").name == "Second"


def test_handing_over_what_is_not_a_pack_document_is_ignored(tmp_path):
    documents = FoundryDocuments(tmp_path / "pf2e")
    documents.add(tmp_path / "elsewhere" / "x.json", item("aaaaaaaaaaaaaaa1", "First", "<p>1</p>"))
    documents.add(tmp_path / "pf2e" / "loose.json", item("aaaaaaaaaaaaaaa1", "First", "<p>1</p>"))
    documents.add(tmp_path / "pf2e" / "actions" / "list.json", [1, 2])
    with pytest.raises(DocumentNotFound):
        documents.find("Compendium.pf2e.actions.Item.aaaaaaaaaaaaaaa1")

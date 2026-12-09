from pathlib import Path

from pf_helper.ingest.clean import (
    CleaningNotes,
    clean_text,
    localize_keys,
    missing_localize_keys,
)
from pf_helper.ingest.foundry_docs import FoundryDocuments
from tests.test_foundry_docs import INITIATE_BELL, item, write_doc


def test_uuid_with_label_keeps_label():
    assert (
        clean_text("Become @UUID[Compendium.pf2e.x.Item.Sickened]{Sickened 2} now")
        == "Become Sickened 2 now"
    )


def test_uuid_without_label_uses_last_segment():
    assert clean_text("See @UUID[Compendium.pf2e.conditionitems.Item.Confused]") == "See Confused"


def test_damage_renders_dice_and_type():
    assert clean_text("deals @Damage[6d6[force]] damage") == "deals 6d6 force damage"


def test_damage_persistent_multitype():
    assert clean_text("@Damage[2d6[persistent,fire]]") == "2d6 persistent fire"


def test_check_with_dc():
    assert clean_text("attempt a @Check[flat|dc:5]") == "attempt a DC 5 flat check"


def test_check_without_dc():
    assert clean_text("a @Check[performance] check") == "a Performance check"


def test_template_renders_distance_and_shape():
    assert clean_text("a @Template[burst|distance:15] area") == "a 15-foot burst area"


def test_inline_roll_keeps_dice_drops_comment():
    assert clean_text("lasts [[/r 1d4 #rounds]] rounds") == "lasts 1d4 rounds"


def test_strips_html_tags_and_unescapes_entities():
    assert clean_text("<p>You&apos;re <strong>gripped</strong></p>") == "You're gripped"


def test_paragraphs_become_blank_line_separated():
    assert clean_text("<p>One</p><p>Two</p>") == "One\n\nTwo"


def test_list_items_become_bullet_lines():
    assert clean_text("<ul><li>A</li><li>B</li></ul>") == "- A\n- B"


def test_empty_input_returns_empty():
    assert clean_text("") == ""
    assert clean_text("   ") == ""


def test_multiple_enrichers_in_one_string():
    html = "Cast @UUID[Compendium.pf2e.x.Item.Fireball]{Fireball} to deal @Damage[6d6[fire]]"
    assert clean_text(html) == "Cast Fireball to deal 6d6 fire"


def test_damage_parenthesized_formula():
    # Real data has parenthesized/expression formulas, not just bare dice.
    assert clean_text("deals @Damage[(1d10+14)[fire]] damage") == "deals (1d10+14) fire damage"


def test_damage_expression_formula():
    assert clean_text("@Damage[floor(@item.level/2)d6[bludgeoning]]") == (
        "floor(@item.level/2)d6 bludgeoning"
    )


def test_damage_typeless_bare_keeps_formula():
    assert clean_text("deals @Damage[10d6] damage") == "deals 10d6 damage"


def test_damage_typeless_drops_options():
    assert clean_text("@Damage[(@actor.level)|options:area-damage] hits") == "(@actor.level) hits"


def test_damage_typeless_with_label_uses_label():
    assert clean_text("take @Damage[1]{1 damage} now") == "take 1 damage now"


# --- @Damage (issue #16). Inputs are taken from the Foundry compendium. ---


def test_typeless_damage_does_not_swallow_a_later_enricher():
    # actions/class/summoner/swarming-assault.json
    html = (
        "It deals @Damage[(ceil(@actor.level / 2))d6|options:area-damage] damage to each "
        "creature in the area, with a @Check[reflex|basic|options:area-effect] save against "
        "your spell DC."
    )
    assert clean_text(html) == (
        "It deals (ceil(@actor.level / 2))d6 damage to each creature in the area, "
        "with a basic Reflex save against your spell DC."
    )


def test_labelled_typed_damage_leaves_no_residue():
    # spells/spells/rank-8/divine-armageddon.json
    html = (
        "<p>@Damage[(@item.level+2)d6[void],(@item.level+2)d6[spirit]|traits:spirit]"
        "{Leveled Void + Spirit Damage}</p>"
    )
    assert clean_text(html) == "Leveled Void + Spirit Damage"


def test_labelled_typed_damage_with_options_uses_label():
    html = "takes @Damage[12d8[fire]|options:damage:material:silver]{12d8 fire damage}."
    assert clean_text(html) == "takes 12d8 fire damage."


def test_damage_label_that_only_names_the_type_does_not_hide_the_dice():
    html = "this deals @Damage[18d6[sonic]]{18d6}, or @Damage[4d6[acid]|options:area-damage]{acid}"
    assert clean_text(html) == "this deals 18d6 sonic, or 4d6 acid"


def test_damage_label_with_the_word_damage_keeps_it():
    html = "takes @Damage[13[bludgeoning]]{bludgeoning damage} equal to the potion's level"
    assert clean_text(html) == "takes 13 bludgeoning damage equal to the potion's level"


def test_damage_label_that_names_something_else_keeps_the_roll_beside_it():
    html = "The damage for @Damage[40[fire]]{Red}, @Damage[50[acid]]{Orange}"
    assert clean_text(html) == "The damage for Red (40 fire), Orange (50 acid)"


def test_damage_label_is_enough_when_the_amount_was_just_written():
    html = (
        "takes 20d8 @Damage[20d8[bludgeoning]|options:area-damage]{bludgeoning}, "
        "@Damage[20d8[piercing]|options:area-damage]{piercing}, or "
        "@Damage[20d8[slashing]|options:area-damage]{slashing} damage"
    )
    assert clean_text(html) == "takes 20d8 bludgeoning, piercing, or slashing damage"
    html = "@Damage[1d6[poison]] or @Damage[1d6[vitality]]{vitality} damage (1 round)"
    assert clean_text(html) == "1d6 poison or vitality damage (1 round)"


def test_damage_label_for_a_computed_formula_is_used_as_written():
    html = (
        "regain @Damage[(2*@item.level)[healing]]{HP} and @Damage[1[healing,vitality]]{1 Hit Point}"
    )
    assert clean_text(html) == "regain HP and 1 Hit Point"


def test_multi_part_damage_label_that_states_everything_is_used():
    html = (
        "@Damage[5d6[bludgeoning],2d8[persistent,electricity]]"
        "{5d6 bludgeoning damage and 2d8 persistent electricity damage}"
    )
    assert clean_text(html) == "5d6 bludgeoning damage and 2d8 persistent electricity damage"


def test_multi_part_damage_keeps_every_part():
    # spells/spells/rank-4/pest-swarm.json
    html = (
        "takes @Damage[2d8[piercing],2d4[slashing]|options:area-damage] damage "
        "(@Check[reflex|basic|options:area-effect] save)."
    )
    assert clean_text(html) == "takes 2d8 piercing plus 2d4 slashing damage (basic Reflex save)."


def test_multi_part_damage_with_formula_parts():
    # spells/focus/murmuration.json
    html = "takes @Damage[(@item.rank)d4[sonic],(@item.rank)d4[piercing]] damage"
    assert clean_text(html) == "takes (@item.rank)d4 sonic plus (@item.rank)d4 piercing damage"


def test_multi_part_damage_with_multi_type_part():
    html = "@Damage[4d6[acid],2d6[persistent,acid]]"
    assert clean_text(html) == "4d6 acid plus 2d6 persistent acid"


def test_damage_formula_commas_are_not_part_separators():
    html = "@Damage[(ternary(gte(@actor.level,17),3,2))d6[mental]] damage"
    assert clean_text(html) == "(ternary(gte(@actor.level,17),3,2))d6 mental damage"


def test_damage_options_and_traits_are_dropped():
    html = "@Damage[6d10[slashing]|options:area-damage|traits:concentrate,manipulate,mental]"
    assert clean_text(html) == "6d10 slashing"


def test_splash_damage_reads_amount_type_splash():
    assert clean_text("@Damage[(5[splash])[cold]] damage") == "5 cold splash damage"


def test_damage_type_chosen_in_play_is_not_printed_as_a_data_path():
    html = "@Damage[4d6[@item.flags.system.rulesSelections.elementalAttack.damage]] damage"
    assert clean_text(html) == "4d6 damage"


def test_two_damage_enrichers_in_one_sentence_stay_separate():
    # spells/focus/murmuration.json
    html = "take @Damage[(@item.rank)d4[piercing]] or @Damage[(@item.rank)d4[sonic]] damage."
    assert clean_text(html) == "take (@item.rank)d4 piercing or (@item.rank)d4 sonic damage."


def test_unclosed_enricher_does_not_swallow_following_text():
    html = "<p>deals @Damage[2d6[fire] damage.</p><p>Then @Damage[1d4[cold]] more.</p>"
    assert clean_text(html).endswith("Then 1d4 cold more.")


# --- @Check and @Template labels and parameters ---


def test_check_label_is_used_and_dc_kept():
    html = "<td>@Check[scouting-lore|dc:20]{Scouting Lore}</td>"
    assert clean_text(html) == "DC 20 Scouting Lore"


def test_check_label_that_states_the_dc_is_not_given_it_twice():
    html = "(@Check[will|dc:38|name:Dimensional Anchor]{DC 38 Will})"
    assert clean_text(html) == "(DC 38 Will)"


def test_check_with_dc_and_basic_save():
    html = "a @Check[reflex|dc:21|basic|name:Corpse Bomb|options:area-effect] save"
    assert clean_text(html) == "a DC 21 basic Reflex save"


def test_check_with_blank_or_computed_dc_prints_no_dc():
    assert clean_text("a @Check[reflex|dc:] save") == "a Reflex save"
    assert clean_text("a @Check[crafting|dc:@self.level] check") == "a Crafting check"


def test_check_old_style_type_parameter():
    assert clean_text("a @Check[type:will|dc:20] save") == "a DC 20 Will save"


def test_flat_check_followed_by_the_word_check_is_not_doubled():
    assert clean_text("a @Check[flat|dc:17|showDC:all] check") == "a DC 17 flat check"


def test_template_label_is_used():
    assert clean_text("a @Template[line|distance:15]{15-foot line}") == "a 15-foot line"


def test_template_old_style_type_parameter():
    assert clean_text("a @Template[type:emanation|distance:20]") == "a 20-foot emanation"


# --- Inline rolls (issue #17) ---


def test_act_roll_with_label_uses_label():
    # actions/basic/escape.json
    html = (
        "Attempt a check using your [[/act escape statistic=unarmed]]{unarmed attack modifier} "
        "against the DC. You can attempt an [[/act escape statistic=acrobatics]]{Acrobatics} "
        "or [[/act escape statistic=athletics]]{Athletics} check instead."
    )
    assert clean_text(html) == (
        "Attempt a check using your unarmed attack modifier against the DC. "
        "You can attempt an Acrobatics or Athletics check instead."
    )


def test_act_roll_without_label_names_the_action():
    assert clean_text("a Diplomacy check to [[/act make-an-impression]] or Request") == (
        "a Diplomacy check to Make an Impression or Request"
    )


def test_act_roll_keeps_its_dc():
    assert clean_text("until it [[/act escape dc=21]]{Escapes}.") == "until it Escapes (DC 21)."
    assert clean_text("they can [[/act escape show-dc=all dc=34]].") == "they can Escape (DC 34)."
    assert clean_text("the DC is [[/act escape dc=18]]{18}") == "the DC is 18"


def test_brace_formula_roll_with_label():
    # actions/archetype/swashbuckler/basic-finisher.json
    html = "you deal the full [[/r {1d6}]]{1d6 damage} from precise strike."
    assert clean_text(html) == "you deal the full 1d6 damage from precise strike."


def test_brace_formula_roll_without_label():
    assert clean_text("gain [[/r {2d6} #Stamina Points]] back") == "gain 2d6 back"


def test_gm_roll_with_and_without_label():
    assert clean_text("for [[/gmr 1d4 #rounds]]{1d4 rounds}.") == "for 1d4 rounds."
    assert clean_text("in [[/gmr 2d6 #Days]] days") == "in 2d6 days"


def test_roll_with_typed_formula():
    assert clean_text("takes [[/r 2d6[fire]]] damage") == "takes 2d6 fire damage"


def test_roll_label_without_the_modifier_keeps_it():
    assert clean_text("its [[/br 1d20+19]]{Deception check}") == "its Deception check (+19)"
    assert clean_text("a [[/r 1d20+12 #Counteract]]{+12} modifier") == "a +12 modifier"


def test_roll_with_comment_and_label():
    # actions/class/summoner/swarming-assault.json
    html = "for the next [[/r 1d4 #Recharge Swarming Assault]]{1d4 rounds}."
    assert clean_text(html) == "for the next 1d4 rounds."


# --- @Localize (issue #18) ---


def test_localize_is_replaced_by_the_translation():
    table = {"PF2E.NPC.Abilities.Glossary.AllAroundVision": "<p>This monster can't be flanked.</p>"}
    html = "<p>@Localize[PF2E.NPC.Abilities.Glossary.AllAroundVision]</p>"
    assert clean_text(html, table) == "This monster can't be flanked."


def test_localized_text_is_cleaned_like_any_description():
    # bestiary-ability-glossary-srd/buck.json, shortened
    table = {
        "PF2E.NPC.Abilities.Glossary.Buck": (
            "<p><strong>Trigger</strong> A creature "
            "@UUID[Compendium.pf2e.actionspf2e.Item.PM5jvValFkbFH3TV]{Mounts} the monster.</p>\n"
            "<hr />\n<p><strong>Effect</strong> The creature takes "
            "@Damage[1d6[bludgeoning]] damage.</p>"
        )
    }
    assert clean_text("<p>@Localize[PF2E.NPC.Abilities.Glossary.Buck]</p>", table) == (
        "Trigger A creature Mounts the monster.\n\n"
        "Effect The creature takes 1d6 bludgeoning damage."
    )


def test_localize_without_a_translation_falls_back_to_the_key_words():
    html = "<p>@Localize[PF2E.NPC.Abilities.Glossary.AllAroundVision]</p>"
    assert clean_text(html) == "All Around Vision"
    assert clean_text(html, {"PF2E.Other": "x"}) == "All Around Vision"


def test_localize_that_refers_to_itself_terminates():
    table = {"A.Loop": "again @Localize[A.Loop]"}
    assert "Loop" in clean_text("@Localize[A.Loop]", table)


def test_localize_keys_lists_references():
    assert localize_keys("<p>@Localize[A.B]</p> x @Localize[C.D]") == ["A.B", "C.D"]
    assert localize_keys("") == []


def test_missing_localize_keys_follows_references_inside_translations():
    table = {"A.Outer": "<p>See @Localize[A.Inner] and @Localize[A.Gone]</p>", "A.Inner": "text"}
    assert missing_localize_keys("@Localize[A.Outer] @Localize[A.Other]", table) == {
        "A.Gone",
        "A.Other",
    }
    assert missing_localize_keys("@Localize[A.Inner]", table) == set()
    assert missing_localize_keys("@Localize[A.Inner]") == {"A.Inner"}
    assert missing_localize_keys("@Localize[A.Loop]", {"A.Loop": "@Localize[A.Loop]"}) == set()


# --- Tables (issue #19) ---


def test_bare_table_cells_are_separated():
    # actions/skill/earn-income.json
    html = (
        '<table class="pf2e remaster"><thead><tr><th>Task Level</th><th>Failure</th>'
        "<th>Trained</th></tr></thead><tbody><tr><td>0</td><td>1 cp</td><td>5 cp</td></tr>"
        "<tr><td>1</td><td>2 cp</td><td>2 sp</td></tr></tbody></table>"
    )
    assert clean_text(html) == "Task Level | Failure | Trained\n0 | 1 cp | 5 cp\n1 | 2 cp | 2 sp"


def test_table_is_set_apart_from_the_text_around_it():
    # actions/skill/learn-a-spell.json
    html = (
        "<p>Before</p><table><thead><tr><th>Magical Tradition</th><th>Corresponding Skill</th>"
        "</tr></thead><tbody><tr><td>Arcane</td><td>Arcana</td></tr></tbody></table><hr />"
        "<p><strong>Requirements</strong> You have a spellcasting class feature.</p>"
    )
    assert clean_text(html) == (
        "Before\n\nMagical Tradition | Corresponding Skill\nArcane | Arcana\n\n"
        "Requirements You have a spellcasting class feature."
    )


def test_table_cells_holding_paragraphs_stay_on_their_row():
    html = "<table><tr><td><p>1</p></td><td><p>Fire</p><p>Hot</p></td></tr></table>"
    assert clean_text(html) == "1 | Fire Hot"


def test_table_cells_holding_enrichers():
    html = (
        "<table><tr><td>@Damage[14d6[spirit]|options:area-damage]{Spirit} "
        "(@Check[reflex|dc:36|basic|options:area-effect]{Reflex})</td><td>Occult</td></tr></table>"
    )
    assert clean_text(html) == "14d6 spirit (DC 36 Reflex) | Occult"


# --- @Embed (issue #24) ---

BREAK_FREE = "Compendium.pf2e.actions.Item.ZL5o9c4jV5fRwTGR"


def _documents(tmp_path: Path, *docs: tuple[str, dict]) -> FoundryDocuments:
    for pack, doc in docs:
        write_doc(tmp_path, pack, doc)
    return FoundryDocuments(tmp_path / "pf2e")


def _break_free(tmp_path: Path) -> FoundryDocuments:
    # actions/class/exemplar/break-free.json
    html = (
        "<p>You can attempt to @UUID[Compendium.pf2e.actionspf2e.Item.Escape] with a +2 "
        "status bonus on your check, then Stride up to twice your Speed.</p>"
    )
    return _documents(tmp_path, ("actions", item("ZL5o9c4jV5fRwTGR", "Break Free", html)))


def test_embed_is_replaced_by_the_cleaned_text_of_its_target(tmp_path):
    # class-features/bands-of-imprisonment.json: the action's rules are only in the embed.
    html = (
        "<p><strong>Transcendence—</strong>@UUID[Compendium.pf2e.actionspf2e.Item.Break Free] "
        '<span class="action-glyph">2</span> (transcendence)</p>\n'
        f"<p>@Embed[{BREAK_FREE} inline]</p>"
    )
    notes = CleaningNotes()
    assert clean_text(html, documents=_break_free(tmp_path), notes=notes) == (
        "Transcendence—Break Free [Two Actions] (transcendence)\n\n"
        "You can attempt to Escape with a +2 status bonus on your check, "
        "then Stride up to twice your Speed."
    )
    assert notes.unresolved_documents == {}


# --- Action costs written in Foundry's action font (issue #91) ---


def test_action_glyph_is_written_as_its_cost_not_as_a_bare_character():
    # equipment/alchemists-fire-lesser.json; it used to read "Activate A Strike".
    html = (
        '<p><strong>Activate</strong> <span class="action-glyph">A</span> Strike</p>\n<hr />\n'
        "<p>Alchemist's fire is a combination of volatile liquids.</p>"
    )
    assert clean_text(html) == (
        "Activate [Single Action] Strike\n\nAlchemist's fire is a combination of volatile liquids."
    )


def test_every_action_glyph_of_a_description_is_written_out():
    # equipment/carrion-cask.json (D), unifying-emblem-sklar-quah.json (1 – 3) and
    # a lower-case reaction and free action as many items write them.
    html = (
        '<p><strong>Activate</strong> <span class="action-glyph">D</span> command, envision</p>'
        '<p><strong>Activate</strong> <span class="action-glyph">1 – 3</span></p>'
        '<p><strong>Activate—Fight On</strong> <span class="action-glyph">r</span> '
        "(concentrate)</p>"
        '<p><strong>Activate</strong> <span class="action-glyph">f</span> envision</p>'
    )
    assert clean_text(html) == (
        "Activate [Two Actions] command, envision\n\n"
        "Activate [Single Action to Three Actions]\n\n"
        "Activate—Fight On [Reaction] (concentrate)\n\n"
        "Activate [Free Action] envision"
    )


def test_action_glyph_with_no_space_around_it_does_not_run_into_the_words():
    html = "<p>Strike<span class=\"action-glyph\">1</span>or<span class='action-glyph'>2</span></p>"
    assert clean_text(html) == "Strike [Single Action] or [Two Actions]"


def test_action_glyph_in_a_translation_and_in_an_embedded_document_is_written_out(tmp_path):
    # static/lang/en.json, PF2E.WeaponPropertyRune.vorpal.Note.criticalSuccess
    translations = {
        "PF2E.Vorpal": 'Snicker-Snack <span class="action-glyph">R</span> (concentrate, death)'
    }
    assert clean_text("<p>@Localize[PF2E.Vorpal]</p>", translations) == (
        "Snicker-Snack [Reaction] (concentrate, death)"
    )
    stance = item(
        "ZL5o9c4jV5fRwTGR", "Break Free", '<p>Leap <span class="action-glyph">1</span></p>'
    )
    documents = _documents(tmp_path, ("actions", stance))
    assert clean_text(f"<p>@Embed[{BREAK_FREE} inline]</p>", documents=documents) == (
        "Leap [Single Action]"
    )


def test_the_older_class_name_for_the_action_font_is_read_too():
    # equipment/dream-lens.json: 57 glyphs are still marked up as `pf2-icon`.
    html = '<p><strong>Activate</strong> <span class="pf2-icon">3</span> envision, Interact</p>'
    assert clean_text(html) == "Activate [Three Actions] envision, Interact"


def test_span_that_is_not_a_readable_action_glyph_keeps_its_text():
    # feats: a skill named inside a span that only carries the glyph as data.
    html = (
        '<p><span data-pf2-action="tumbleThrough" data-pf2-glyph="A">Acrobatics</span> '
        '<span class="action-glyph">?</span> <span class="glyph">2</span></p>'
    )
    assert clean_text(html) == "Acrobatics ? 2"


def test_description_that_is_only_an_embed_gets_the_text_through_two_levels(tmp_path):
    # equipment/bell-implement.json embeds class-features/bell.json, which embeds its benefits.
    bell = item(
        "DK1LCE5pd0YCY11c",
        "Bell",
        "<p>Bells symbolize the power that sounds hold over others.</p>"
        "<h3><strong>Initiate Benefit</strong></h3>"
        "<p>@Embed[Compendium.pf2e.class-features.Item.M0UnQTqofeg1npcl inline]</p>",
        "feat",
        category="classfeature",
    )
    documents = _documents(tmp_path, ("class-features", bell), ("class-features", INITIATE_BELL))
    html = "<p>@Embed[Compendium.pf2e.class-features.Item.DK1LCE5pd0YCY11c inline]</p>"
    assert clean_text(html, documents=documents) == (
        "Bells symbolize the power that sounds hold over others.\n\n"
        "Initiate Benefit\n\n"
        "You can use your bell implement to create three different kinds of music. "
        "You gain the Ring Bell activity."
    )


def test_embed_mid_sentence_leaves_no_hole(tmp_path):
    documents = _documents(tmp_path, ("actions", item("aaaaaaaaaaaaaaaa", "Leap", "a long jump")))
    html = "<p>You make @Embed[Compendium.pf2e.actions.Item.aaaaaaaaaaaaaaaa inline] at once.</p>"
    assert clean_text(html, documents=documents) == "You make a long jump at once."


def test_embed_whose_target_is_missing_falls_back_to_a_name_and_is_noted(tmp_path):
    documents = _break_free(tmp_path)
    notes = CleaningNotes()
    by_name = "Compendium.pf2e.actions.Item.Ring Bell"
    by_id = "Compendium.pf2e.nowhere.Item.abcdefgh12345678"
    html = f"<p>@Embed[{by_name} inline]</p><p>@Embed[{by_id} inline]{{Chime}}</p>"
    assert clean_text(html, documents=documents, notes=notes) == "Ring Bell\n\nChime"
    assert notes.unresolved_documents == {
        by_name: "no such document in pack actions",
        by_id: "no pack named nowhere",
    }


def test_embed_without_a_document_lookup_is_never_empty_text():
    notes = CleaningNotes()
    html = "<p>@Embed[Compendium.pf2e.actionspf2e.Item.Ring Bell inline]</p>"
    assert clean_text(html, notes=notes) == "Ring Bell"
    assert notes.unresolved_documents == {
        "Compendium.pf2e.actionspf2e.Item.Ring Bell": "no Foundry documents to look in"
    }
    # With neither a label nor a name in the UUID, the id is all there is to show.
    assert clean_text(f"<p>@Embed[{BREAK_FREE} inline]</p>") == "ZL5o9c4jV5fRwTGR"


def test_embed_of_a_document_with_no_text_shows_its_name(tmp_path):
    documents = _documents(
        tmp_path, ("actions", item("ZL5o9c4jV5fRwTGR", "Break Free", "<p> </p>"))
    )
    notes = CleaningNotes()
    assert clean_text(f"@Embed[{BREAK_FREE} inline]", documents=documents, notes=notes) == (
        "Break Free"
    )
    assert notes.unresolved_documents == {BREAK_FREE: "the document has no text"}


def test_document_that_embeds_itself_terminates(tmp_path):
    loop = item("ZL5o9c4jV5fRwTGR", "Break Free", f"<p>Run.</p><p>@Embed[{BREAK_FREE} inline]</p>")
    documents = _documents(tmp_path, ("actions", loop))
    notes = CleaningNotes()
    assert clean_text(f"@Embed[{BREAK_FREE} inline]", documents=documents, notes=notes) == (
        "Run.\n\nBreak Free"
    )
    assert notes.unresolved_documents == {BREAK_FREE: "the document embeds itself"}


def test_two_documents_that_embed_each_other_terminate(tmp_path):
    one = "Compendium.pf2e.actions.Item.oneoneoneoneone1"
    two = "Compendium.pf2e.actions.Item.twotwotwotwotwo2"
    documents = _documents(
        tmp_path,
        ("actions", item("oneoneoneoneone1", "One", f"<p>First.</p>@Embed[{two} inline]")),
        ("actions", item("twotwotwotwotwo2", "Two", f"<p>Second.</p>@Embed[{one} inline]")),
    )
    assert clean_text(f"@Embed[{one} inline]", documents=documents) == "First.\n\nSecond.\n\nOne"


def test_the_same_document_may_be_embedded_twice_side_by_side(tmp_path):
    html = f"<p>@Embed[{BREAK_FREE} inline]</p><p>@Embed[{BREAK_FREE} inline]</p>"
    text = clean_text(html, documents=_break_free(tmp_path))
    assert text.count("You can attempt to Escape") == 2


def test_runaway_nesting_stops_at_a_name(tmp_path):
    chain = [
        (
            "actions",
            item(
                f"link{n:012}",
                f"Link {n}",
                f"<p>{n}</p>@Embed[Compendium.pf2e.actions.Item.link{n + 1:012} inline]",
            ),
        )
        for n in range(12)
    ]
    notes = CleaningNotes()
    text = clean_text(
        "@Embed[Compendium.pf2e.actions.Item.link000000000000 inline]",
        documents=_documents(tmp_path, *chain),
        notes=notes,
    )
    assert text.startswith("0\n\n1\n\n2")
    assert "11" not in text
    assert text.splitlines()[-1].startswith("Link ")
    assert list(notes.unresolved_documents.values()) == ["nested too deeply"]


def test_embed_options_reach_the_embedded_feat(tmp_path):
    # journals/classes.json embeds feats with a header, traits and their source.
    documents = _documents(tmp_path, ("class-features", INITIATE_BELL))
    uuid = "Compendium.pf2e.class-features.Item.M0UnQTqofeg1npcl"
    text = clean_text(f"@Embed[{uuid} inline header=true traits=true]", documents=documents)
    assert text.startswith("Initiate Benefit (Bell) (Level 1)\n\nTraits thaumaturge\n\nYou can")
    assert clean_text(f"@Embed[{uuid} inline=true]", documents=documents).startswith("You can")


def test_embed_that_is_not_inline_carries_a_caption(tmp_path):
    documents = _break_free(tmp_path)
    assert clean_text(f"@Embed[{BREAK_FREE}]", documents=documents).endswith("Speed.\n\nBreak Free")
    assert clean_text(f"@Embed[{BREAK_FREE}]{{The escape}}", documents=documents).endswith(
        "Speed.\n\nThe escape"
    )
    assert clean_text(f"@Embed[{BREAK_FREE} caption=false]", documents=documents).endswith("Speed.")
    assert clean_text(f"@Embed[uuid={BREAK_FREE} inline]", documents=documents).endswith("Speed.")


def test_translation_missing_inside_an_embedded_document_is_noted(tmp_path):
    documents = _documents(
        tmp_path, ("actions", item("ZL5o9c4jV5fRwTGR", "Break Free", "@Localize[PF2E.Gone.Key]"))
    )
    notes = CleaningNotes()
    assert clean_text(f"@Embed[{BREAK_FREE} inline]", documents=documents, notes=notes) == "Key"
    assert notes.missing_translations == {"PF2E.Gone.Key"}


def test_embed_inside_a_translation_is_resolved(tmp_path):
    table = {"PF2E.Wrapper": f"<p>As follows.</p><p>@Embed[{BREAK_FREE} inline]</p>"}
    text = clean_text("@Localize[PF2E.Wrapper]", table, _break_free(tmp_path))
    assert text.startswith("As follows.\n\nYou can attempt to Escape")


def test_embeds_can_be_shown_as_a_pointer_to_the_document(tmp_path):
    documents = _documents(
        tmp_path,
        ("class-features", INITIATE_BELL),
        ("actions", item("ZL5o9c4jV5fRwTGR", "Break Free", "<p>Escape.</p>")),
        ("feats", item("featfeatfeatfeat", "Cut & Run", "<p>Go.</p>", "feat", category="class")),
        ("spells", item("spelspelspelspel", "Fireball", "<p>Boom.</p>", "spell")),
        ("other", item("otherotherother1", "Odd Thing", "<p>Hm.</p>", "effect")),
    )
    html = "".join(
        f"<p>@Embed[Compendium.pf2e.{pack}.Item.{doc_id} inline]</p>"
        for pack, doc_id in (
            ("class-features", "M0UnQTqofeg1npcl"),
            ("actions", "ZL5o9c4jV5fRwTGR"),
            ("feats", "featfeatfeatfeat"),
            ("spells", "spelspelspelspel"),
            ("other", "otherotherother1"),
        )
    )
    notes = CleaningNotes()
    assert clean_text(html, documents=documents, notes=notes, embed_names=True) == (
        "See the class feature Initiate Benefit (Bell).\n\n"
        "See the action Break Free.\n\n"
        "See the feat Cut & Run.\n\n"
        "See the spell Fireball.\n\n"
        "See Odd Thing."
    )
    assert notes.unresolved_documents == {}


def test_embed_shown_as_a_pointer_still_reports_a_missing_document(tmp_path):
    notes = CleaningNotes()
    uuid = "Compendium.pf2e.actions.Item.Ring Bell"
    text = clean_text(
        f"@Embed[{uuid} inline]", documents=_break_free(tmp_path), notes=notes, embed_names=True
    )
    assert text == "Ring Bell"
    assert notes.unresolved_documents == {uuid: "no such document in pack actions"}


# --- @UUID that gives only an id (issue #24) ---


def test_unlabelled_uuid_by_id_reads_as_the_document_name(tmp_path):
    # ancestries/kholo.json ends in a link to its journal page, by id alone.
    journal = {
        "_id": "45SK8rdbbxvEHfMn",
        "name": "Ancestries",
        "pages": [{"_id": "xBV8oGvecw7abZxc", "name": "Kholo", "text": {"content": "<p>x</p>"}}],
    }
    documents = _documents(tmp_path, ("journals", journal))
    uuid = (
        "Compendium.pf2e.journals.JournalEntry.45SK8rdbbxvEHfMn.JournalEntryPage.xBV8oGvecw7abZxc"
    )
    assert clean_text(f"<p><em>@UUID[{uuid}]</em></p>", documents=documents) == "Kholo"
    assert clean_text(f"@UUID[{uuid}]{{Kholo page}}", documents=documents) == "Kholo page"


def test_unlabelled_uuid_by_id_that_cannot_be_found_is_noted(tmp_path):
    notes = CleaningNotes()
    uuid = "Compendium.pf2e.journals.JournalEntry.45SK8rdbbxvEHfMn"
    assert clean_text(f"@UUID[{uuid}]", documents=_break_free(tmp_path), notes=notes) == (
        "45SK8rdbbxvEHfMn"
    )
    assert notes.unresolved_documents == {uuid: "no pack named journals"}


def test_unlabelled_uuid_by_name_needs_no_lookup(tmp_path):
    # "Prestidigitation" is sixteen letters, as long as an id; it must not be
    # looked up, reported or changed.
    notes = CleaningNotes()
    html = "@UUID[Compendium.pf2e.spells-srd.Item.Prestidigitation]"
    assert clean_text(html, documents=_break_free(tmp_path), notes=notes) == "Prestidigitation"
    assert clean_text(html, notes=notes) == "Prestidigitation"
    assert notes.unresolved_documents == {}


def test_unlabelled_uuid_to_a_heading_reads_as_the_heading():
    # feats/class/gunslinger/level-6/munitions-machinist.json links to a section
    # of a journal page; it used to read "Jkl5KOZih7MoMqAJ#quick-alchemy-benefits".
    uuid = (
        "Compendium.pf2e.journals.JournalEntry.vx5FGEG34AxI2dow.JournalEntryPage."
        "Jkl5KOZih7MoMqAJ#quick-alchemy-benefits"
    )
    notes = CleaningNotes()
    assert clean_text(f"<p>You gain the @UUID[{uuid}] benefits.</p>", notes=notes) == (
        "You gain the Quick Alchemy Benefits benefits."
    )
    assert notes.unresolved_documents == {}


def test_missing_localize_keys_still_reports_without_documents():
    assert missing_localize_keys("@Localize[A.B] @Embed[Compendium.pf2e.x.Item.Y inline]") == {
        "A.B"
    }

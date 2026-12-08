"""Convert Foundry-enriched HTML descriptions into clean plain text.

Order matters: resolve enrichers (which can contain text we keep) *before*
stripping HTML, then normalize whitespace.

Enrichers are read with a bracket-matching scan rather than one regex per
kind. Their bodies nest brackets (`@Damage[4d6[fire],4d6[cold]]`,
`[[/r 2d6[fire]]]`), which a regex either cuts short or runs past.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from bs4 import BeautifulSoup

# The start of anything this module rewrites: a named enricher or an inline roll.
_OPENER = re.compile(r"@(UUID|Damage|Check|Template|Embed|Localize)\[|\[\[")
# The display text an author may put straight after an enricher.
_LABEL = re.compile(r"\{([^{}]*)\}")
_LOCALIZE = re.compile(r"@Localize\[([^\[\]]*)\]")
# A translation may itself hold @Localize; this stops one that refers to itself.
_MAX_LOCALIZE_DEPTH = 5

_SAVES = frozenset({"fortitude", "reflex", "will"})
_SMALL_WORDS = frozenset({"a", "an", "and", "for", "in", "of", "on", "or", "the", "to"})
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
# A formula that needs no parentheses to be read as one amount: "5", "2d6".
_SIMPLE_AMOUNT = re.compile(r"\(\s*(\d+(?:d\d+)?)\s*\)")
# A d20 roll, whose useful part for a reader is the modifier.
_D20_ROLL = re.compile(r"\{?\(?1d20\s*([+-])\s*(\d+)\)?\}?")
_CHECK_NOUN = re.compile(r"\s*checks?\b", re.IGNORECASE)
_BRACKETED = re.compile(r"\[([^\[\]]*)\]")
_TOKEN = re.compile(r"[a-z0-9]+")
# A number or dice term in rendered damage: "5", "14d6".
_AMOUNT = re.compile(r"\d+(?:d\d+)?")
# Words of a rendered roll that a label may leave out without losing a rule:
# "plus" is our own joiner and "untyped" is Foundry's marker for no type.
_NOT_A_FACT = frozenset({"plus", "untyped"})
# How far back an amount written just before an enricher still counts as stated.
_PRECEDING_CHARS = 40


def localize_keys(html: str) -> list[str]:
    """List the translation keys a description refers to with `@Localize`.

    Args:
        html: A Foundry description, before cleaning.

    Returns:
        The keys, in order of appearance.
    """
    return [m.group(1).strip() for m in _LOCALIZE.finditer(html or "")]


def missing_localize_keys(html: str, translations: Mapping[str, str] | None = None) -> set[str]:
    """Find the translation keys a description needs and the table does not have.

    Follows references the way `clean_text` does: a translation may itself
    refer to another key, and that one can be missing too.

    Args:
        html: A Foundry description, before cleaning.
        translations: Foundry's translation table, by dotted key.

    Returns:
        The keys `clean_text` would have to replace with the words of the key.
    """
    table = translations or {}
    missing: set[str] = set()
    seen: set[str] = set()
    pending = localize_keys(html)
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        if key in table:
            pending.extend(localize_keys(table[key]))
        else:
            missing.add(key)
    return missing


def _closing_bracket(text: str, start: int) -> int:
    """Index of the `]` that closes the `[` at `start`, or -1.

    Gives up at a tag: no enricher spans one, so an opener with no closer must
    not swallow the text up to some later, unrelated bracket.
    """
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i
        elif ch == "<":
            return -1
    return -1


def _split_top_level(text: str, sep: str) -> list[str]:
    """Split on `sep` where it is outside every bracket and parenthesis."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in text:
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return parts


def _params(parts: list[str]) -> dict[str, str]:
    """Read the `key:value` and bare-flag parameters of an enricher."""
    params: dict[str, str] = {}
    for part in parts:
        key, _, value = part.partition(":")
        params[key.strip()] = value.strip()
    return params


def _title_from_slug(slug: str) -> str:
    """`make-an-impression` -> `Make an Impression`."""
    words = [w for w in slug.strip().split("-") if w]
    titled = [w if i and w in _SMALL_WORDS else w.capitalize() for i, w in enumerate(words)]
    return " ".join(titled)


def _words_from_key(key: str) -> str:
    """`PF2E.NPC.Abilities.Glossary.AllAroundVision` -> `All Around Vision`."""
    return _CAMEL_BOUNDARY.sub(" ", key.strip().rsplit(".", 1)[-1])


def _states(text: str, number: str) -> bool:
    """Whether `text` already shows `number` as a number of its own."""
    return re.search(rf"(?<!\d){re.escape(number)}(?!\d)", text) is not None


def _render_uuid(body: str, label: str | None) -> str:
    return label if label is not None else body.rsplit(".", 1)[-1].strip()


def _render_damage_part(part: str) -> str:
    """One `formula[type,...]` component -> `formula type ...`."""
    formula: list[str] = []
    types: list[str] = []
    # A bracket inside the formula's parentheses, as in (5[splash])[fire], tags
    # that term rather than naming the damage type; it reads best after the type.
    flavors: list[str] = []
    paren_depth = 0
    i = 0
    while i < len(part):
        ch = part[i]
        if ch == "[":
            close = _closing_bracket(part, i)
            if close < 0:
                formula.append(part[i:])
                break
            names = [t.strip() for t in part[i + 1 : close].split(",")]
            (flavors if paren_depth else types).extend(names)
            i = close + 1
            continue
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
        formula.append(ch)
        i += 1
    amount = _SIMPLE_AMOUNT.sub(r"\1", "".join(formula).strip())
    # A type that is a data reference (@item.flags...) is chosen in play; the
    # surrounding prose names the choices.
    named = [t for t in types + flavors if t and not t.startswith("@")]
    return " ".join([amount, *named]).strip()


def _render_damage(body: str, label: str | None, preceding: str) -> str:
    """Render damage, preferring the author's label unless it loses the roll.

    Labels are usually the better text (`{2d8 fire and 2d8 poison damage}`),
    but some name only what the link is for: `@Damage[14d6[force]]{Force}`,
    `@Damage[40[fire]]{Red}`. The dice and the type must survive those.

    Args:
        body: The text between the enricher's brackets.
        label: The author's display text, if any.
        preceding: The cleaned text just before the enricher, where an author
            may already have written the amount ("20d8 @Damage[...]{fire}").
    """
    # Everything after the first top-level "|" is roll options and traits.
    payload = _split_top_level(body, "|")[0]
    parts = [_render_damage_part(p) for p in _split_top_level(payload, ",")]
    rendered = " plus ".join(p for p in parts if p)
    # A formula over @actor or @item data has no fixed amount to lose, and its
    # label is the only readable form of it.
    if label is None or "@" in payload:
        return rendered if label is None else label
    said = set(_TOKEN.findall(label.lower()))
    nearby = said | set(_TOKEN.findall(preceding.lower()))
    wanted = set(_TOKEN.findall(rendered.lower())) - _NOT_A_FACT
    if said <= wanted | {"damage"}:
        # The label only repeats part of the roll, so the roll says it all.
        if wanted <= nearby:
            return label
        return f"{rendered} damage" if "damage" in said else rendered
    if any(_AMOUNT.fullmatch(token) and token not in nearby for token in wanted):
        return f"{label} ({rendered})"
    return label


def _render_check(body: str, label: str | None, following: str) -> str:
    """Render the way Foundry labels the link: `DC 20 basic Reflex`.

    The prose supplies the noun ("... save", "... check"), so none is added,
    except for a flat check, which Foundry labels in full.
    """
    parts = [p.strip() for p in body.split("|")]
    kinds = [k.strip().lower() for k in parts[0].removeprefix("type:").split(",") if k.strip()]
    params = _params(parts[1:])
    dc = params.get("dc", "")
    adjustment = params.get("adjustment", "")
    if dc.isdigit() and adjustment.lstrip("+-").isdigit():
        dc = str(int(dc) + int(adjustment))
    if label is not None:
        text = label
    else:
        names = []
        for kind in kinds:
            if kind == "flat":
                names.append("flat" if _CHECK_NOUN.match(following) else "flat check")
            else:
                names.append(_title_from_slug(kind))
        text = " or ".join(names)
        if "basic" in params and _SAVES.issuperset(kinds):
            text = f"basic {text}"
    # A DC that is not a number (blank, "@self.level") is worked out in play.
    if dc.isdigit() and not _states(text, dc):
        text = f"DC {dc} {text}"
    return text


def _render_template(body: str, label: str | None) -> str:
    if label is not None:
        return label
    parts = [p.strip() for p in body.split("|")]
    shape = parts[0].removeprefix("type:").strip()
    distance = _params(parts[1:]).get("distance")
    return f"{distance}-foot {shape}" if distance else shape


def _render_roll(body: str, label: str | None) -> str:
    """Render `[[/r 1d4 #rounds]]`, `[[/act escape dc=20]]` and their kin."""
    body = body.strip()
    command, _, rest = body.partition(" ") if body.startswith("/") else ("", "", body)
    if command == "/act":
        tokens = rest.split()
        options = dict(t.split("=", 1) for t in tokens[1:] if "=" in t)
        text = label if label is not None else _title_from_slug(tokens[0] if tokens else "")
        dc = options.get("dc", "")
        if dc.isdigit() and not _states(text, dc):
            text = f"{text} (DC {dc})"
        return text
    formula = rest.split("#", 1)[0].strip()
    if label is not None:
        # A label such as {Deception check} hides the modifier the roll carries.
        d20 = _D20_ROLL.fullmatch(formula)
        if d20 and not re.search(r"\d", label):
            return f"{label} ({d20.group(1)}{d20.group(2)})"
        return label
    formula = _BRACKETED.sub(lambda m: " " + m.group(1).replace(",", " "), formula)
    return " ".join(formula.replace("{", "").replace("}", "").split())


def _render_localize(
    key: str, label: str | None, translations: Mapping[str, str] | None, depth: int
) -> str:
    translated = (translations or {}).get(key.strip())
    if translated is not None and depth < _MAX_LOCALIZE_DEPTH:
        # Translations are descriptions in their own right, enrichers included.
        return _resolve_enrichers(translated, translations, depth + 1)
    # Never nothing: for some entries this reference is the whole description.
    return label or _words_from_key(key)


def _resolve_enrichers(text: str, translations: Mapping[str, str] | None, depth: int = 0) -> str:
    out: list[str] = []
    pos = 0
    while (m := _OPENER.search(text, pos)) is not None:
        name = m.group(1)
        if name is None:
            # "[[": the roll ends where both brackets are closed again.
            close = _closing_bracket(text, m.start())
            ok = close > m.start() + 2 and text[close - 1] == "]"
            body = text[m.start() + 2 : close - 1] if ok else ""
        else:
            close = _closing_bracket(text, m.end() - 1)
            ok = close >= 0
            body = text[m.end() : close] if ok else ""
        if not ok:
            # Not something we can read; leave it and look further on.
            out.append(text[pos : m.end()])
            pos = m.end()
            continue
        out.append(text[pos : m.start()])
        label_match = _LABEL.match(text, close + 1)
        label = label_match.group(1) if label_match else None
        pos = label_match.end() if label_match else close + 1
        if name is None:
            out.append(_render_roll(body, label))
        elif name == "UUID":
            out.append(_render_uuid(body, label))
        elif name == "Damage":
            preceding = "".join(out[-6:])[-_PRECEDING_CHARS:]
            out.append(_render_damage(body, label, preceding))
        elif name == "Check":
            out.append(_render_check(body, label, text[pos : pos + 16]))
        elif name == "Template":
            out.append(_render_template(body, label))
        elif name == "Embed":
            # The embedded document is its own entry; only a label is text here.
            out.append(label or "")
        else:
            out.append(_render_localize(body, label, translations, depth))
    out.append(text[pos:])
    return "".join(out)


def _html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    # Convert list items to "- item" lines.
    for li in soup.find_all("li"):
        li.insert_before("- ")
        li.append("\n")
    # Paragraphs and block elements become blank-line separated.
    for block in soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "caption"]):
        block.append("\n\n")
    # One line per table row with the cells set apart, so that "0" and "1 cp"
    # cannot read as "01 cp". Innermost rows first: a nested table is then
    # already plain text when the cell around it is read.
    for row in reversed(soup.find_all("tr")):
        cells = [
            " ".join(c.get_text().split()) for c in row.find_all(["td", "th"], recursive=False)
        ]
        row.replace_with(" | ".join(cells) + "\n")
    for table in soup.find_all("table"):
        table.insert_before("\n\n")
        table.append("\n\n")
    text = soup.get_text()
    return text


def _normalize_ws(text: str) -> str:
    # Collapse runs of spaces/tabs, trim each line, collapse 3+ newlines to 2.
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def clean_text(html: str, translations: Mapping[str, str] | None = None) -> str:
    """Resolve Foundry enrichers, strip HTML, and normalize whitespace.

    Args:
        html: A Foundry description.
        translations: Foundry's translation table, by dotted key, for the
            `@Localize[KEY]` references in `html`. A reference with no entry
            becomes the words of its key rather than nothing.

    Returns:
        Plain text, with paragraphs separated by blank lines.
    """
    if not html:
        return ""
    return _normalize_ws(_html_to_text(_resolve_enrichers(html, translations)))

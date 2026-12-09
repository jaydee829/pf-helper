"""Convert Foundry-enriched HTML descriptions into clean plain text.

Order matters: resolve enrichers (which can contain text we keep) *before*
stripping HTML, then normalize whitespace.

Enrichers are read with a bracket-matching scan rather than one regex per
kind. Their bodies nest brackets (`@Damage[4d6[fire],4d6[cold]]`,
`[[/r 2d6[fire]]]`), which a regex either cuts short or runs past.

Two enrichers stand for text that is kept somewhere else: `@Localize` in
Foundry's translation files and `@Embed` in another compendium document. Both
are replaced by that text, cleaned in the same pass, and whatever could not be
found is written down in a `CleaningNotes` for the build to report.
"""

from __future__ import annotations

import functools
import html as html_lib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser

from bs4 import BeautifulSoup
from bs4.builder import HTMLParserTreeBuilder

from pf_helper.ingest.action_costs import glyph_cost
from pf_helper.ingest.foundry_docs import Document, DocumentNotFound, FoundryDocuments

# The start of anything this module rewrites: a named enricher or an inline roll.
_OPENER = re.compile(r"@(UUID|Damage|Check|Template|Embed|Localize)\[|\[\[")
# The display text an author may put straight after an enricher.
_LABEL = re.compile(r"\{([^{}]*)\}")
_LOCALIZE = re.compile(r"@Localize\[([^\[\]]*)\]")
# A translation may hold @Localize and an embedded document @Embed; this stops
# text that refers to itself, and any chain too long to be meant.
_MAX_NESTING = 5
# One parameter of an @Embed: a word, or key=value where the value may be quoted.
_EMBED_PART = re.compile(r'(?:[^\s"]+|"[^"]*")+')
# A Foundry document id. Sixteen letters can also be a name ("Prestidigitation"),
# which is told apart by reading as a capitalised word.
_DOCUMENT_ID = re.compile(r"[A-Za-z0-9]{16}")
_MARKUP_OR_SPACE = re.compile(r"<[^>]*>|&nbsp;|\s+")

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
    notes = CleaningNotes()
    _resolve_enrichers(html or "", _Context(translations or {}, None, notes))
    return notes.missing_translations


@dataclass
class CleaningNotes:
    """What cleaning a description could not resolve.

    Pass one to `clean_text` to have it filled in.

    Attributes:
        missing_translations: `@Localize` keys with no entry in the table,
            wherever they were met: in the description, in another
            translation or in an embedded document.
        unresolved_documents: Why, by UUID, for each `@Embed` whose document
            could not be shown and each unlabelled `@UUID` that gives only an
            id and could not be named.
    """

    missing_translations: set[str] = field(default_factory=set)
    unresolved_documents: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Context:
    """Where enrichers get outside text from, and how deep the pass is in it."""

    translations: Mapping[str, str]
    documents: FoundryDocuments | None = None
    notes: CleaningNotes | None = None
    depth: int = 0
    # The documents being embedded around the text in hand, outermost first.
    embedding: tuple[str, ...] = ()
    # Whether an embed is shown as a pointer to its document, not as its text.
    embed_names: bool = False

    def inside(self, embedded: str | None = None) -> _Context:
        """The context for text pulled in from a translation or a document."""
        embedding = self.embedding if embedded is None else (*self.embedding, embedded)
        return replace(self, depth=self.depth + 1, embedding=embedding)

    def unresolved(self, uuid: str, reason: str) -> None:
        if self.notes is not None:
            self.notes.unresolved_documents[uuid] = reason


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


def _last_segment(uuid: str) -> str:
    return uuid.rsplit(".", 1)[-1].strip()


def _is_document_id(segment: str) -> bool:
    return _DOCUMENT_ID.fullmatch(segment) is not None and not (
        segment[0].isupper() and segment[1:].islower()
    )


def _find(uuid: str, ctx: _Context) -> tuple[Document | None, str]:
    """The document a UUID names, or None and why not."""
    if ctx.documents is None:
        return None, "no Foundry documents to look in"
    try:
        return ctx.documents.find(uuid), ""
    except DocumentNotFound as exc:
        return None, str(exc)


def _render_uuid(body: str, label: str | None, ctx: _Context) -> str:
    if label is not None:
        return label
    body, _, heading = body.partition("#")
    if heading.strip():
        # A link into a section of a page (`...JournalEntryPage.<id>#quick-alchemy-benefits`):
        # the section is what it refers to, and its slug is the readable part.
        return _title_from_slug(heading)
    last = _last_segment(body)
    # Most links name their target; one that gives an id would read as noise.
    if not _is_document_id(last):
        return last
    uuid = body.strip()
    document, problem = _find(uuid, ctx)
    if document is None:
        ctx.unresolved(uuid, problem)
        return last
    return html_lib.escape(document.name)


def _embed_config(body: str) -> tuple[str, dict[str, object]]:
    """Read `UUID inline header=true` the way Foundry does.

    Returns:
        The UUID and the options; a bare `inline` counts as `inline=true`.
    """
    options: dict[str, object] = {}
    words: list[str] = []
    for part in _EMBED_PART.findall(body):
        key, has_value, value = part.partition("=")
        if not has_value:
            words.append(part.strip('"'))
            continue
        value = value.strip('"')
        options[key] = {"true": True, "false": False}.get(value.lower(), value)
    if "inline" in words:
        words.remove("inline")
        options.setdefault("inline", True)
    uuid = options.pop("uuid", None)
    # A UUID by name can hold spaces ("...Item.Ring Bell"), which split it.
    return (uuid if isinstance(uuid, str) else " ".join(words)), options


# What to call an embedded document when pointing at it. A class feature is
# a `feat` item in Foundry, told apart by its category.
_FEAT_KINDS = {"classfeature": "class feature", "ancestryfeature": "ancestry feature"}
_KINDS = {"action": "action", "spell": "spell"}


def _pointer(document: Document) -> str:
    """`See the class feature Spellstrike.`, for where the text itself is left out."""
    if document.kind == "feat":
        kind = _FEAT_KINDS.get(str(document.details.get("category")), "feat")
    else:
        kind = _KINDS.get(document.kind or "", "")
    name = html_lib.escape(document.name)
    return f"See the {kind} {name}." if kind else f"See {name}."


def _render_embed(body: str, label: str | None, ctx: _Context) -> str:
    """Put the embedded document's text where the embed stands.

    The text is HTML with enrichers of its own, so it goes through the same
    pass. When it cannot be shown the embed becomes a name instead: for some
    entries the embed is the whole description.
    """
    uuid, options = _embed_config(body)
    document, problem = _find(uuid, ctx)
    if document is not None:
        if ctx.embed_names:
            return _pointer(document)
        if uuid in ctx.embedding:
            problem = "the document embeds itself"
        elif ctx.depth >= _MAX_NESTING:
            problem = "nested too deeply"
        else:
            content = _resolve_enrichers(document.embed_html(options), ctx.inside(uuid))
            if _MARKUP_OR_SPACE.sub("", content):
                # Foundry sets an embed that is not inline apart as a figure,
                # captioned with the label or the document's name.
                if not options.get("inline") and options.get("caption") is not False:
                    content += f"<p>{label or html_lib.escape(document.name)}</p>"
                return content
            problem = "the document has no text"
    ctx.unresolved(uuid, problem)
    if label:
        return label
    return html_lib.escape(document.name) if document is not None else _last_segment(uuid)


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


def _render_localize(key: str, label: str | None, ctx: _Context) -> str:
    translated = ctx.translations.get(key.strip())
    if translated is None and ctx.notes is not None:
        ctx.notes.missing_translations.add(key.strip())
    if translated is not None and ctx.depth < _MAX_NESTING:
        # Translations are descriptions in their own right, enrichers included.
        return _resolve_enrichers(translated, ctx.inside())
    # Never nothing: for some entries this reference is the whole description.
    return label or _words_from_key(key)


def _resolve_enrichers(text: str, ctx: _Context) -> str:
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
            out.append(_render_uuid(body, label, ctx))
        elif name == "Damage":
            preceding = "".join(out[-6:])[-_PRECEDING_CHARS:]
            out.append(_render_damage(body, label, preceding))
        elif name == "Check":
            out.append(_render_check(body, label, text[pos : pos + 16]))
        elif name == "Template":
            out.append(_render_template(body, label))
        elif name == "Embed":
            out.append(_render_embed(body, label, ctx))
        else:
            out.append(_render_localize(body, label, ctx))
    out.append(text[pos:])
    return "".join(out)


_BLOCK_TAGS = frozenset({"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "caption"})
# A start tag that only `_soup_to_text` knows how to lay out.
_TABLE_TAG = re.compile(r"<(?:tr|table)\b", re.IGNORECASE)
# What Beautiful Soup's html.parser tree builder knows about tags, and
# `_TextStream` has to know too: which never have contents, and which hold
# text that `get_text` leaves out or whitespace that it keeps.
_BUILDER = HTMLParserTreeBuilder()
_VOID_TAGS = frozenset(_BUILDER.empty_element_tags or ())
_UNREAD_TEXT_TAGS = frozenset(_BUILDER.string_containers)
_KEEP_SPACE_TAGS = frozenset(_BUILDER.preserve_whitespace_tags)
_ASCII_SPACES = "\x20\x0a\x09\x0c\x0d"


@functools.cache
def _reference_text(reference: str) -> str:
    """The text Beautiful Soup makes of `&reference;` (`amp`, `#160`, `#x2014`).

    Asked of Beautiful Soup itself, once per distinct reference: it has rules
    of its own here (Windows-1252 for `&#150;`, `&T` left as written in
    "AT&T") and they are not the same in every version.
    """
    # The letters keep a reference to a space or a tab from being collapsed
    # as whitespace-only text; the tag keeps the markup from looking like a
    # file name, which Beautiful Soup warns about.
    return BeautifulSoup(f"<b>x&{reference};x</b>", "html.parser").get_text()[1:-1]


class _NeedsSoup(Exception):
    """The markup has a table, which `_TextStream` does not lay out."""


class _TextStream(HTMLParser):
    """`_soup_to_text` for markup without tables, without building the tree.

    Most of what Beautiful Soup costs is the tree of objects it builds, and
    all that is wanted here is the text, with a marker before each list item
    and a break after each block. This reads the same parser events Beautiful
    Soup reads and keeps only the stack of open tags, which is enough to know
    where each element ends, and so to write the text straight out.

    It follows Beautiful Soup's html.parser tree builder decision for
    decision (how an end tag closes the elements still open inside it, which
    text is whitespace to be collapsed, which text is not for reading), so
    that its output is the same character for character; tests hold the two
    side by side.
    """

    def __init__(self) -> None:
        # Beautiful Soup resolves character references itself, in its own way.
        super().__init__(convert_charrefs=False)
        self._out: list[str] = []
        self._data: list[str] = []
        self._open: list[str] = []
        # Void tags seen, each of which swallows one later end tag of its name.
        self._closed_void: list[str] = []
        self._unread = 0
        self._keep_space = 0

    def text(self) -> str:
        """The text of everything fed in. Call after `close`."""
        self._end_text()
        while self._open:
            self._pop()
        return "".join(self._out)

    def _end_data(self, read: bool) -> None:
        # Text arrives in pieces (around each character reference); what
        # counts as "only whitespace" is decided on the pieces joined.
        if not self._data:
            return
        data = "".join(self._data)
        self._data = []
        if not self._keep_space and not data.strip(_ASCII_SPACES):
            data = "\n" if "\n" in data else " "
        if read:
            self._out.append(data)

    def _end_text(self) -> None:
        self._end_data(read=not self._unread)

    def _push(self, tag: str) -> None:
        if tag == "li":
            self._out.append("- ")
        self._open.append(tag)
        if tag in _UNREAD_TEXT_TAGS:
            self._unread += 1
        if tag in _KEEP_SPACE_TAGS:
            self._keep_space += 1

    def _pop(self) -> str:
        tag = self._open.pop()
        if tag in _UNREAD_TEXT_TAGS:
            self._unread -= 1
        if tag in _KEEP_SPACE_TAGS:
            self._keep_space -= 1
        if tag == "li":
            self._out.append("\n")
        elif tag in _BLOCK_TAGS:
            self._out.append("\n\n")
        return tag

    def _close(self, tag: str) -> None:
        self._end_text()
        # An end tag closes its element and every element still open inside
        # it; one that matches nothing open is ignored.
        if tag in self._open:
            while self._pop() != tag:
                pass

    def _start(self, tag: str) -> None:
        if tag in ("tr", "table"):
            raise _NeedsSoup
        self._end_text()
        self._push(tag)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._start(tag)
        if tag in _VOID_TAGS:
            self._close(tag)
            self._closed_void.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._start(tag)
        self._close(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in self._closed_void:
            self._closed_void.remove(tag)
        else:
            self._close(tag)

    def handle_data(self, data: str) -> None:
        self._data.append(data)

    def handle_charref(self, name: str) -> None:
        self._data.append(_reference_text(f"#{name}"))

    def handle_entityref(self, name: str) -> None:
        self._data.append(_reference_text(name))

    def _not_text(self, data: str) -> None:
        self._end_text()
        self._data.append(data)
        self._end_data(read=False)

    handle_comment = handle_decl = handle_pi = _not_text

    def unknown_decl(self, data: str) -> None:
        if not data.upper().startswith("CDATA["):
            self._not_text(data)
            return
        self._end_text()
        self._data.append(data[len("CDATA[") :])
        self._end_data(read=True)


def _html_to_text(html: str) -> str:
    if _TABLE_TAG.search(html) is None:
        stream = _TextStream()
        try:
            stream.feed(html)
            stream.close()
            return stream.text()
        # AssertionError is how html.parser gives up on markup; Beautiful Soup
        # then has its own way of going on.
        except (_NeedsSoup, AssertionError):
            pass
    return _soup_to_text(html)


def _soup_to_text(html: str) -> str:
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


# An element set in Foundry's action font: its text is the symbol to draw.
# `pf2-icon` is the class the font went by before `action-glyph`.
_ACTION_GLYPH = re.compile(
    r"""<span\s[^>]*\bclass\s*=\s*["'][^"']*\b(?:action-glyph|pf2-icon)\b[^"']*["'][^>]*>"""
    r"""([^<]*)</span>""",
    re.IGNORECASE,
)
# What a written-out cost may stand directly against, before it and after it.
_OPENS = frozenset(" \t\r\n([")
_CLOSES = frozenset(" \t\r\n)].,;:")


def _write_action_costs(html: str) -> str:
    """Replace each action glyph with its cost in words (`[Two Actions]`).

    Left as markup, a glyph comes out as the character that selects the symbol
    in the font ("Activate 2 (manipulate)"), which says nothing to a reader
    without the font.
    """

    def written(match: re.Match[str]) -> str:
        cost = glyph_cost(html_lib.unescape(match.group(1)))
        if cost is None:
            return match.group(0)
        # The symbol is set apart by its own width; the words need a space.
        before = html[match.start() - 1 : match.start()]
        after = html[match.end() : match.end() + 1]
        lead = "" if not before or before in _OPENS else " "
        trail = "" if not after or after in _CLOSES else " "
        return f"{lead}{cost}{trail}"

    return _ACTION_GLYPH.sub(written, html)


def clean_text(
    html: str,
    translations: Mapping[str, str] | None = None,
    documents: FoundryDocuments | None = None,
    notes: CleaningNotes | None = None,
    *,
    embed_names: bool = False,
) -> str:
    """Resolve Foundry enrichers, strip HTML, and normalize whitespace.

    An action cost set in Foundry's action font is written out in words
    (`[Single Action]`, `[Reaction]`), as a statblock's are.

    Args:
        html: A Foundry description.
        translations: Foundry's translation table, by dotted key, for the
            `@Localize[KEY]` references in `html`. A reference with no entry
            becomes the words of its key rather than nothing.
        documents: The compendium's documents, for the text an `@Embed[UUID]`
            pulls in and the name of a document linked by id alone. An embed
            that cannot be resolved becomes its label or the document's name
            rather than nothing.
        notes: Filled in with what could not be resolved, if given.
        embed_names: Show an embedded document as a pointer to it ("See the
            class feature Spellstrike.") instead of its text. For text whose
            embedded documents the reader can look up on their own.

    Returns:
        Plain text, with paragraphs separated by blank lines.
    """
    if not html:
        return ""
    ctx = _Context(translations or {}, documents, notes, embed_names=embed_names)
    # After the enrichers: the text they pull in has glyphs of its own.
    resolved = _write_action_costs(_resolve_enrichers(html, ctx))
    return _normalize_ws(_html_to_text(resolved))

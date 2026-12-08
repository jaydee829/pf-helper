"""HTML to text without building a tree gives what Beautiful Soup gave (#25)."""

from __future__ import annotations

import random

import pytest

from pf_helper.ingest import clean
from pf_helper.ingest.clean import _html_to_text, _soup_to_text, _TextStream, clean_text


def _streamed(html: str) -> str:
    """The text from the stream alone, so a silent fall back to the tree cannot pass."""
    stream = _TextStream()
    stream.feed(html)
    stream.close()
    return stream.text()


SNIPPETS = [
    "",
    "plain text, no markup",
    "<p>One.</p><p>Two.</p>",
    "<p>Deal 2d6 &amp; push &lt; 5 feet &gt; away&nbsp;now &mdash; done.</p>",
    "<p>&#160;&#x2014;&#8212;&#150;&#9;&#32;&#0;&#x110000;&#xZZ; &#; &bogus; AT&T &c. Q&A; &lt</p>",
    "<ul><li>first</li><li>second <strong>bold</strong></li></ul>",
    "<ol>\n  <li>a</li>\n  <li>b</li>\n</ol>\n<p>after</p>",
    "<ul><li>unclosed<li>items<p>and a paragraph</ul>trailing",
    "<p>nested <p>paragraphs</p> are not closed for you</p>",
    "<p>stray end tags </span></div> are ignored</p></p></li>",
    "<div><p>closing the div closes the paragraph</div> after",
    "<p>line one<br>line two<br/>line three</br>four</p>",
    "<p>a <br></br> b</p> <hr> <img src='x.png'> <p/>empty<span/>",
    "<p>   </p><p>\n\n  \n</p><p> \t </p>x<b> </b>y<i>\n</i>z",
    "<pre>  keep   this\n\n   spacing  </pre><p>  not   this  </p><textarea> \n </textarea>",
    "<p>before<!-- a comment -->after<!----> <!-- two --></p>",
    "<!DOCTYPE html><p>doctype</p><?php echo 1 ?><![CDATA[ raw <b> ]]><![if x]>",
    "<p>text<script>var hidden = '<p>not text</p>';</script><style>p { x: y }</style>shown</p>",
    "<ruby>k<rp>(</rp><rt>reading <b>bold</b></rt><rp>)</rp></ruby><template>t<p>u</p></template>",
    "<script><li>item in a script</li></script><rt><p>block in rt</p></rt>",
    "<h1>Title</h1><h2>Sub</h2><div>body <span>inline</span></div><caption>cap</caption>",
    "<P CLASS='x'>Upper <B>case</B> tags</P><LI>item</LI>",
    "<p>damage < 5 and 3 > 2 <not a tag",
    "<p>unterminated <b",
    "<a href='x'>link</a><td>cell outside a row</td><th>head</th>",
    "<svg:rect/><x-custom>custom</x-custom><p attr attr=1 attr=2>dupes</p>",
    "<p>entity at the end &amp",
    "&amp;<p>&nbsp;</p>&#10;<p>&#13;&#10;</p>\r\n<p>\x0c</p>",
    "<li>bare item</li>text<li>another</li>",
    "<div><ul><li><p>deep</p><ul><li>deeper</li></ul></li></ul></div>",
]


@pytest.mark.parametrize("html", SNIPPETS)
def test_the_stream_gives_what_the_tree_gave(html):
    assert _streamed(html) == _soup_to_text(html)
    assert _html_to_text(html) == _soup_to_text(html)


_TAGS = ["p", "div", "li", "ul", "b", "span", "br", "hr", "h2", "pre", "script", "rt", "td", "a"]
_TEXTS = ["word", " ", "\n", "  \n ", "&amp;", "&#160;", "&nbsp;", "&x", "a < b", "\t", "x&#9;"]


def _random_markup(rng: random.Random) -> str:
    parts = []
    for _ in range(rng.randint(1, 25)):
        kind = rng.random()
        tag = rng.choice(_TAGS)
        if kind < 0.35:
            parts.append(f"<{tag}>")
        elif kind < 0.6:
            parts.append(f"</{tag}>")
        elif kind < 0.65:
            parts.append(f"<{tag}/>")
        elif kind < 0.68:
            parts.append("<!-- c -->")
        else:
            parts.append(rng.choice(_TEXTS))
    return "".join(parts)


def test_the_stream_gives_what_the_tree_gave_on_markup_nobody_would_write():
    # Tags opened, closed and left open at random: the cases a list of
    # examples would not think of. Seeded, so a failure can be run again.
    rng = random.Random(25)
    for _ in range(3000):
        html = _random_markup(rng)
        assert _streamed(html) == _soup_to_text(html), html


TABLES = [
    "<table><tr><td>0</td><td>1 cp</td></tr></table>",
    "<p>Earn income:</p><table><thead><tr><th>Level</th><th>DC</th></tr></thead>"
    "<tbody><tr><td>1</td><td>15</td></tr></tbody></table><p>after</p>",
    "<tr><td>row without a table</td></tr>",
    "<TABLE><TR><TD>upper</TD></TR></TABLE>",
    "<table><tr><td><table><tr><td>inner</td></tr></table></td><td>outer</td></tr></table>",
]


@pytest.mark.parametrize("html", TABLES)
def test_markup_with_a_table_is_still_laid_out_by_the_tree(html, monkeypatch):
    with pytest.raises(clean._NeedsSoup):
        _streamed(html)
    assert _html_to_text(html) == _soup_to_text(html)


def test_a_table_never_reaches_the_stream(monkeypatch):
    def no_stream():
        raise AssertionError("the stream was tried")

    monkeypatch.setattr(clean, "_TextStream", no_stream)
    assert "0 | 1 cp" in _html_to_text(TABLES[0])


def test_cleaning_a_description_reads_the_same_as_before():
    html = (
        "<p>You gain a +1 status bonus.</p>\n<hr />\n"
        "<ul>\n<li><strong>Critical Success</strong> Unaffected.</li>\n"
        "<li><strong>Failure</strong> 2d6 &amp; prone.</li>\n</ul>"
    )
    assert clean_text(html) == (
        "You gain a +1 status bonus.\n\n- Critical Success Unaffected.\n\n- Failure 2d6 & prone."
    )

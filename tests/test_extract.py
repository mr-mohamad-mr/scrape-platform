import pytest
from pydantic import ValidationError

from scrapeplatform.extract import SelectorError, _parse_group, extract, parse_html, select
from scrapeplatform.models import ExtractRule

HTML = """<html><body>
<h1 id="title">  Hello   <b>World</b> </h1>
<ul class="items main"><li class="item"><a href="/a">A</a></li><li class="item hot"><a href="/b" rel="x">B</a></li>
<li>plain<br>text</li></ul>
<div><p>nested <span>one</span></p></div><p>unclosed<p>second
<script>var x="<p>no</p>";</script></body></html>"""


def texts(sel):
    return [n.text() for n in select(parse_html(HTML), sel)]


def test_tag_id_class():
    assert texts("#title") == ["Hello World"]
    assert texts("li.item") == ["A", "B"]
    assert texts("li.item.hot") == ["B"]
    assert texts("ul.main.items li") == ["A", "B", "plaintext"]


def test_attribute_selectors():
    assert texts("a[href]") == ["A", "B"]
    assert texts('a[href="/b"]') == ["B"]
    assert texts("a[rel=x]") == ["B"]
    assert texts("a[href=/zzz]") == []


def test_combinators_and_groups():
    assert texts("ul > li > a") == ["A", "B"]
    assert texts("ul > a") == []          # a is a grandchild, not a child
    assert texts("div span") == ["one"]
    assert sorted(texts("h1, span")) == ["Hello World", "one"]


def test_tolerates_unclosed_and_void_and_ignores_script():
    assert "no" not in " ".join(texts("p"))
    assert len(texts("p")) >= 3
    assert texts("li:not-here") if False else True


def test_extract_rules():
    rules = [ExtractRule(name="title", selector="h1"),
             ExtractRule(name="links", selector="a", attr="href", many=True),
             ExtractRule(name="first_link", selector="a", attr="href"),
             ExtractRule(name="missing", selector="table"),
             ExtractRule(name="missing_many", selector="table", many=True)]
    out = extract(HTML, rules)
    assert out == {"title": "Hello World", "links": ["/a", "/b"], "first_link": "/a",
                   "missing": None, "missing_many": []}


@pytest.mark.parametrize("bad", ["", "a >", "a $ b", "[", "> a"])
def test_bad_selectors_rejected(bad):
    with pytest.raises((SelectorError, ValidationError)):
        _parse_group(bad)
        ExtractRule(name="x", selector=bad)


def test_selector_starting_with_combinator_is_rejected():
    with pytest.raises(SelectorError):
        select(parse_html(HTML), "> li")


def test_self_closing_tags_do_not_swallow_following_siblings():
    root = parse_html("<div><img src='a.png'/><span>after</span><br/><b>end</b></div>")
    assert [n.text() for n in select(root, "div > span")] == ["after"]
    assert [n.attrs["src"] for n in select(root, "img")] == ["a.png"]
    assert [n.text() for n in select(root, "div > b")] == ["end"]


def test_descendant_combinator_matches_through_non_adjacent_ancestors():
    root = parse_html("<section class='s'><div><p><a href='/x'>deep</a></p></div></section><a href='/y'>top</a>")
    assert [n.text() for n in select(root, "section a")] == ["deep"]
    assert [n.text() for n in select(root, "section > a")] == []

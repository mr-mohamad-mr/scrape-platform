"""Dependency-free CSS-selector extraction on top of ``html.parser``.

Supported selector syntax: ``tag``, ``*``, ``#id``, ``.class``, ``[attr]``,
``[attr=value]``, compound selectors (``a.btn[href]``), descendant (``a b``),
child (``a > b``) combinators and comma-separated groups. Deliberately small:
enough for real scraping rules, easy to audit.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from .models import ExtractRule

VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                  "source", "track", "wbr"})


class SelectorError(ValueError):
    pass


@dataclass(eq=False)
class Node:
    tag: str
    attrs: dict[str, str]
    parent: "Node | None" = None
    children: list["Node | str"] = field(default_factory=list)

    def text(self) -> str:
        parts: list[str] = []

        def walk(n: Node) -> None:
            for c in n.children:
                if isinstance(c, str):
                    parts.append(c)
                else:
                    walk(c)

        walk(self)
        return re.sub(r"\s+", " ", "".join(parts)).strip()

    def iter_elements(self):
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.iter_elements()


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self._cur = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: (v or "") for k, v in attrs}, self._cur)
        self._cur.children.append(node)
        if tag not in VOID:
            self._cur = node

    def handle_startendtag(self, tag, attrs):
        self._cur.children.append(Node(tag, {k: (v or "") for k, v in attrs}, self._cur))

    def handle_endtag(self, tag):
        n = self._cur
        while n is not self.root:  # tolerate unclosed tags: pop to the matching ancestor
            if n.tag == tag:
                self._cur = n.parent or self.root
                return
            n = n.parent or self.root

    def handle_data(self, data):
        if self._cur.tag not in ("script", "style"):
            self._cur.children.append(data)


def parse_html(html: str) -> Node:
    b = _TreeBuilder()
    b.feed(html)
    b.close()
    return b.root


# ---------------------------------------------------------------- selectors
_TOKEN = re.compile(r"""\s*(?P<comb>>)\s*|(?P<ws>\s+)|(?P<tag>\*|[a-zA-Z][\w-]*)|\#(?P<id>[\w-]+)|\.(?P<cls>[\w-]+)
    |\[(?P<attr>[\w-]+)(?:=(?P<val>"[^"]*"|'[^']*'|[^\]]*))?\]""", re.X)


@dataclass
class Compound:
    tag: str | None = None
    id: str | None = None
    classes: list[str] = field(default_factory=list)
    attrs: list[tuple[str, str | None]] = field(default_factory=list)

    def matches(self, n: Node) -> bool:
        if self.tag and self.tag != "*" and n.tag != self.tag:
            return False
        if self.id and n.attrs.get("id") != self.id:
            return False
        have = set(n.attrs.get("class", "").split())
        if any(c not in have for c in self.classes):
            return False
        for k, v in self.attrs:
            if k not in n.attrs or (v is not None and n.attrs[k] != v):
                return False
        return True


def _parse_group(text: str) -> list[tuple[str, Compound]]:
    """Returns [(combinator_to_previous, compound), ...] left to right."""
    out: list[tuple[str, Compound]] = []
    comb, cur, pos, text = " ", None, 0, text.strip()
    if not text:
        raise SelectorError("empty selector")
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise SelectorError(f"bad selector near {text[pos:]!r}")
        pos = m.end()
        if m.group("comb") or m.group("ws"):
            if cur is None and not out:
                if m.group("comb"):
                    raise SelectorError("selector starts with a combinator")
                continue
            if cur is not None:
                out.append((comb, cur))
                cur = None
            comb = ">" if m.group("comb") else (comb if comb == ">" else " ")
            continue
        if cur is None:
            cur = Compound()
        if m.group("tag"):
            cur.tag = m.group("tag").lower()
        elif m.group("id"):
            cur.id = m.group("id")
        elif m.group("cls"):
            cur.classes.append(m.group("cls"))
        else:
            val = m.group("val")
            if val is not None and val[:1] in "\"'":
                val = val[1:-1]
            cur.attrs.append((m.group("attr"), val))
    if cur is None:
        raise SelectorError("selector ends with a combinator")
    out.append((comb, cur))
    return out


def _match_chain(n: Node, chain: list[tuple[str, Compound]], i: int) -> bool:
    comb, comp = chain[i]
    if not comp.matches(n):
        return False
    if i == 0:
        return True
    prev_comb = comb
    p = n.parent
    if prev_comb == ">":
        return p is not None and p.tag != "#root" and _match_chain(p, chain, i - 1)
    while p is not None and p.tag != "#root":
        if _match_chain(p, chain, i - 1):
            return True
        p = p.parent
    return False


def select(root: Node, selector: str) -> list[Node]:
    groups = [_parse_group(g) for g in selector.split(",")]
    return [n for n in root.iter_elements() if any(_match_chain(n, g, len(g) - 1) for g in groups)]


def extract(html: str, rules: list[ExtractRule]) -> dict[str, str | list[str] | None]:
    root = parse_html(html)
    out: dict[str, str | list[str] | None] = {}
    for rule in rules:
        nodes = select(root, rule.selector)
        vals = [(n.attrs.get(rule.attr) if rule.attr else n.text()) for n in nodes]
        vals = [v for v in vals if v is not None]
        out[rule.name] = vals if rule.many else (vals[0] if vals else None)
    return out

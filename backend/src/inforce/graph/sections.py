"""Section trees and the operations amendments apply to them, as pure functions.

A section's text at a moment is an immutable tree of ``Node``s (the clause tree of DESIGN §7,
without positions). Every operation of ``graph.instructions`` maps to a function here that returns
a new tree or raises ``ApplyError`` with the reason it cannot be applied: a target that does not
exist, words that do not occur exactly as the instruction says, a paragraph added where one
already is. Nothing is repaired silently; the derivation records the failure as a conflict.

**Lineage** is a clause's identity across versions (DESIGN §5, §10). A revised paragraph keeps
its lineage, and so does each child that keeps its label; a redesignated paragraph keeps its
lineage at its new path; an added paragraph gets a new lineage. Lineage ids are assigned by the
caller (``Lineages``), so they are deterministic for a given history.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace

from inforce.graph.designations import LEVEL_STYLES, styles
from inforce.graph.instructions import HEADING, INTRO, SEARCH, TextEdit
from inforce.parse.markers import letter_ordinal, roman_value
from inforce.parse.tree import Clause

RESERVED = "[Reserved]"
PARAGRAPH = "paragraph"
TEXT = "text"
TABLE = "table"
ELISION = "elision"


class ApplyError(ValueError):
    """An operation cannot be applied to the section as it reads; the message says why."""


@dataclass(frozen=True, slots=True)
class Node:
    label: str  # the last path segment: "a", "iii", "text-1", "table-1"; "" for the section
    kind: str  # a ClauseKind value
    text: str
    marker: str | None = None
    heading: str | None = None
    level: int | None = None
    lineage: str = ""
    source: str = ""  # where the text came from: a clause version id, or "edit:<edge id>"
    attrs: tuple[tuple[str, str], ...] = ()  # ("elided", "true") for a quoted placeholder
    children: tuple[Node, ...] = ()

    def walk(self, prefix: str = "") -> Iterator[tuple[str, Node]]:
        """``(path, node)`` for this node and every descendant, in document order."""
        yield prefix, self
        for child in self.children:
            yield from child.walk(f"{prefix}/{child.label}" if prefix else child.label)

    def find(self, path: str) -> Node | None:
        node: Node | None = self
        for label in [p for p in path.split("/") if p]:
            assert node is not None
            node = next((c for c in node.children if c.label == label), None)
            if node is None:
                return None
        return node

    @property
    def elided(self) -> bool:
        """A quoted placeholder ("(a) * * *") or stars: the text is not part of the change."""
        return self.kind == ELISION or ("elided", "true") in self.attrs


def _split(path: str) -> list[str]:
    return [p for p in path.split("/") if p]


def _parent(path: str) -> str:
    return "/".join(_split(path)[:-1])


def _label(path: str) -> str:
    return _split(path)[-1]


def _replace_at(root: Node, path: str, change: Callable[[Node | None], Node | None]) -> Node:
    """A new tree with the node at ``path`` replaced by ``change(old)`` (``None`` removes it).

    ``change`` receives ``None`` when no node is there; inserting a new child keeps sibling order
    by the CFR numbering (``insert_order``).
    """
    labels = _split(path)
    if not labels:
        new = change(root)
        if new is None:
            raise ApplyError("cannot remove the section through a paragraph operation")
        return new

    def rebuild(node: Node, depth: int) -> Node:
        label = labels[depth]
        children = list(node.children)
        index = next((i for i, c in enumerate(children) if c.label == label), None)
        if depth == len(labels) - 1:
            new = change(children[index] if index is not None else None)
            if index is None:
                if new is not None:
                    children.insert(insert_order(children, new), new)
            elif new is None:
                del children[index]
            else:
                children[index] = new
            return replace(node, children=tuple(children))
        if index is None:
            raise ApplyError(f"no paragraph {'/'.join(labels[: depth + 1])}")
        children[index] = rebuild(children[index], depth + 1)
        return replace(node, children=tuple(children))

    return rebuild(root, 0)


def _ordinal(node: Node) -> tuple[int, int] | None:
    """(level, ordinal) of a paragraph from its label, for ordering siblings."""
    if node.kind != PARAGRAPH or node.level is None:
        return None
    style = LEVEL_STYLES[min(node.level - 1, len(LEVEL_STYLES) - 1)]
    label = node.label.split("~")[0]
    value: int | None
    if style == "number":
        value = int(label) if label.isdigit() else None
    elif style == "roman":
        value = roman_value(label)
    else:
        value = letter_ordinal(label)
    return (node.level, value) if value is not None else None


def insert_order(siblings: list[Node], new: Node) -> int:
    """Where a new child goes: before the first paragraph sibling numbered after it; otherwise
    after the last paragraph (blocks after the paragraphs, such as the source citation, stay
    last)."""
    rank = _ordinal(new)
    last_paragraph = -1
    for index, sibling in enumerate(siblings):
        if sibling.kind == PARAGRAPH:
            last_paragraph = index
            other = _ordinal(sibling)
            if (
                rank is not None
                and other is not None
                and other[0] == rank[0]
                and other[1] > rank[1]
            ):
                return index
    if new.kind != PARAGRAPH and new.kind not in (TEXT,):
        return len(siblings)
    return last_paragraph + 1


def level_for(label: str, parent_level: int) -> int:
    """The CFR level a label takes under a parent paragraph of ``parent_level`` (0: section)."""
    level = parent_level + 1
    if LEVEL_STYLES[min(level - 1, len(LEVEL_STYLES) - 1)] not in styles(label):
        raise ApplyError(f"label ({label}) does not fit level {level}")
    return level


# -- lineages -------------------------------------------------------------------------------------


@dataclass
class Lineages:
    """Deterministic lineage ids for one section's history: ``make(path)`` for a paragraph born at
    ``path`` gives ``base(path)``, or ``base(path) + "~n"`` if that id was used before."""

    base: Callable[[str], str]
    used: set[str] = field(default_factory=set)

    def make(self, path: str) -> str:
        candidate = self.base(path)
        number = 1
        while candidate in self.used:
            number += 1
            candidate = f"{self.base(path)}~{number}"
        self.used.add(candidate)
        return candidate

    def adopt(self, root: Node) -> None:
        self.used.update(node.lineage for _, node in root.walk() if node.lineage)


def relineage(node: Node, path: str, lineages: Lineages, old: Node | None) -> Node:
    """Give a quoted node lineages: a node at a path the old tree had keeps that lineage."""
    lineage = old.lineage if old is not None and old.lineage else lineages.make(path)
    children = []
    for child in node.children:
        previous = old.find(child.label) if old is not None else None
        child_path = f"{path}/{child.label}" if path else child.label
        children.append(relineage(child, child_path, lineages, previous))
    return replace(node, lineage=lineage, children=tuple(children))


def strip_elisions(node: Node) -> Node:
    """Quoted content without the stars and "* * *" placeholders it carries."""
    children = tuple(strip_elisions(c) for c in node.children if not c.elided)
    return replace(node, children=children)


def _merge(old: Node, quoted: Node) -> Node:
    """The quoted node over the old one.

    * A placeholder ("(a) * * *"): the node's own text stays as it was, and its quoted children
      are merged into the old ones.
    * No stars among the quoted children: they are the new set (revising a paragraph reprints it
      whole, with its subparagraphs; Document Drafting Handbook ch. 2).
    * Stars only after the node's own text, with no subparagraph quoted: they stand for the
      paragraphs after it, so the node has no subparagraphs now (eCFR codifies § 1010.380(a)(1)(ii)
      this way on 2025-03-26).
    * Otherwise each child the quotation leaves out (stars, or a "(1) * * *" placeholder) stays as
      it was, a quoted child is merged into the old one of its label, and new children are put in
      order.
    """
    if quoted.elided:
        return replace(old, children=_merge_children(old, quoted.children))
    children = quoted.children
    if not any(c.elided for c in children):
        return quoted
    stars_at_end_only = all(c.kind == ELISION for c in children if c.elided) and not any(
        c.kind == PARAGRAPH for c in children if not c.elided
    )
    if stars_at_end_only and children[-1].elided:
        return replace(quoted, children=tuple(c for c in children if not c.elided))
    return replace(quoted, children=_merge_children(old, children))


def _merge_children(old: Node, children: tuple[Node, ...]) -> tuple[Node, ...]:
    """Old children with the quoted ones merged in; old children not quoted stay."""
    by_label = {c.label: c for c in children if c.kind != ELISION}
    merged: list[Node] = []
    for child in old.children:
        replacement = by_label.pop(child.label, None)
        merged.append(child if replacement is None else _merge(child, replacement))
    for child in by_label.values():
        if child.elided:
            raise ApplyError(f"the quotation keeps paragraph {child.label}, which is not there")
        merged.insert(insert_order(merged, child), child)
    return tuple(merged)


# -- operations -----------------------------------------------------------------------------------


def resolve(root: Node, target: str, *, edit: TextEdit | None = None) -> str:
    """The real path of a target: a plain path, or a search target."""
    if target == INTRO:
        found = next((path for path, n in root.walk() if path and n.kind == TEXT), None)
        if found is None or "/" in found:
            raise ApplyError("the section has no introductory text")
        return found
    if target == HEADING:
        return ""
    if target == SEARCH:
        words = (edit.remove if edit and edit.remove not in (None, ".") else None) or (
            edit.anchor if edit else None
        )
        if not words:
            raise ApplyError("nothing to search for")
        hits = [path for path, n in root.walk() if words in n.text]
        if len(hits) != 1:
            raise ApplyError(f"{words!r} is in {len(hits)} nodes of the section, not exactly one")
        return hits[0]
    if target.startswith("*"):  # "*table-1": the n-th table anywhere in the section
        kind, _, number = target[1:].rpartition("-")
        hits = [path for path, n in root.walk() if path and n.kind == kind]
        if not number.isdigit() or len(hits) < int(number):
            raise ApplyError(f"the section has no {target[1:]}")
        return hits[int(number) - 1]
    if "/" in target and target.rsplit("/", 1)[1].startswith(TABLE + "-"):
        parent, _, name = target.rpartition("/")
        holder = root.find(parent)
        if holder is None:
            raise ApplyError(f"no paragraph {parent}")
        nth = int(name.split("-")[1])
        tables = [f"{parent}/{c.label}" for c in holder.children if c.kind == TABLE]
        if not tables:
            # "Table 1 to paragraph (b)" printed after (b), as its sibling: the tables between
            # (b) and the next paragraph.
            above = _parent(parent)
            siblings = list((root.find(above) or root).children)
            index = next(i for i, c in enumerate(siblings) if c.label == _label(parent))
            for sibling in siblings[index + 1 :]:
                if sibling.kind == PARAGRAPH:
                    break
                if sibling.kind == TABLE:
                    tables.append(f"{above}/{sibling.label}" if above else sibling.label)
        if len(tables) < nth:
            raise ApplyError(f"paragraph {parent} has no table {nth}")
        return tables[nth - 1]
    return target


def revise(root: Node, target: str, quoted: Node, lineages: Lineages) -> Node:
    path = resolve(root, target)
    old = root.find(path)
    if old is None:
        raise ApplyError(f"no {path or 'section'} to revise")
    new = relineage(strip_elisions(_merge(old, quoted)), path, lineages, old)
    return _replace_at(root, path, lambda _: replace(new, label=old.label))


def revise_text(root: Node, target: str, quoted: Node) -> Node:
    """The node's own text (and heading) from the quotation; its children are kept."""
    path = resolve(root, target)
    old = root.find(path)
    if old is None:
        raise ApplyError(f"no {path or 'section'} to revise")
    if quoted.elided:
        raise ApplyError(f"the quotation of {path or 'the section'} has no new text")
    return _replace_at(
        root,
        path,
        lambda _: replace(old, text=quoted.text, heading=quoted.heading, source=quoted.source),
    )


def add(root: Node, target: str, quoted: Node, lineages: Lineages) -> Node:
    old = root.find(target)
    if old is not None and old.text.strip() != RESERVED:
        raise ApplyError(f"paragraph {target} already exists")
    parent = root.find(_parent(target))
    if parent is None:
        raise ApplyError(f"no paragraph {_parent(target)} to add {_label(target)} to")
    new = relineage(strip_elisions(quoted), target, lineages, old)
    return _replace_at(root, target, lambda _: replace(new, label=_label(target)))


def remove(root: Node, target: str) -> Node:
    path = resolve(root, target)
    if not path or root.find(path) is None:
        raise ApplyError(f"no paragraph {path} to remove")
    return _replace_at(root, path, lambda _: None)


def reserve(root: Node, target: str, lineages: Lineages) -> Node:
    """The paragraph becomes "[Reserved]" (its children go); it keeps its lineage."""
    path = resolve(root, target)
    old = root.find(path)
    if old is None:
        parent = root.find(_parent(path))
        if parent is None:
            raise ApplyError(f"no paragraph {_parent(path)} to reserve {path} in")
        level = level_for(_label(path), parent.level or 0)
        old = Node(_label(path), PARAGRAPH, "", marker=f"({_label(path)})", level=level,
                   lineage=lineages.make(path))  # fmt: skip
    reserved = replace(old, text=RESERVED, heading=None, children=())
    return _replace_at(root, path, lambda _: reserved)


def redesignate(root: Node, pairs: tuple[tuple[str, str], ...], lineages: Lineages) -> Node:
    """Move paragraphs to new paths, all at once (so "(2) and (3) as (3) and (4)" works).

    A destination under a path that does not exist gets that path as an empty paragraph, as when
    "(a)(3) as (a)(3)(i)" leaves an empty "(3)" holding the old text as "(i)".
    """
    moving: list[tuple[str, Node]] = []
    tree = root
    for source, destination in pairs:
        node = tree.find(source)
        if node is None:
            raise ApplyError(f"no paragraph {source} to redesignate")
        moving.append((destination, node))
        tree = _replace_at(tree, source, lambda _: None)
    for destination, node in moving:
        labels = _split(destination)
        for depth in range(1, len(labels)):
            ancestor = "/".join(labels[:depth])
            if tree.find(ancestor) is None:
                parent = tree.find("/".join(labels[: depth - 1]))
                assert parent is not None or depth == 1
                level = level_for(labels[depth - 1], (parent.level or 0) if parent else 0)
                empty = Node(labels[depth - 1], PARAGRAPH, "", marker=f"({labels[depth - 1]})",
                             level=level, lineage=lineages.make(ancestor))  # fmt: skip
                tree = _replace_at(tree, ancestor, _const(empty))
        if tree.find(destination) is not None:
            raise ApplyError(f"paragraph {destination} already exists")
        parent = tree.find(_parent(destination))
        level = level_for(_label(destination), (parent.level or 0) if parent else 0)
        moved = _relabel(node, _label(destination), level)
        tree = _replace_at(tree, destination, _const(moved))
    return tree


def _const(node: Node) -> Callable[[Node | None], Node | None]:
    return lambda _: node


def _relabel(node: Node, label: str, level: int) -> Node:
    """The node under a new label and level; its children follow it one level down each."""
    children = tuple(
        _relabel(c, c.label, level + 1) if c.kind == PARAGRAPH else c for c in node.children
    )
    marker = f"({label})" if node.marker is not None or node.kind == PARAGRAPH else None
    return replace(node, label=label, marker=marker, level=level, children=children)


# -- word edits -----------------------------------------------------------------------------------

_ABBREVIATION = re.compile(r"(?:\b[A-Z]\.|\b(?:No|Nos|Sec|Secs|Inc|Co|Corp|Ltd|U\.S|e\.g|i\.e)\.)$")


def sentences(text: str) -> list[tuple[int, int]]:
    """Spans of the sentences in ``text`` (a period, question or exclamation mark, then a space
    and a capital), not split after abbreviations such as "U.S." or "No."."""
    spans: list[tuple[int, int]] = []
    start = 0
    for match in re.finditer('[.?!]["\u201d\u2019)]?\\s+(?=[A-Z(\u201c"])', text):
        if _ABBREVIATION.search(text[start : match.start() + 1]):
            continue
        spans.append((start, match.end()))
        start = match.end()
    spans.append((start, len(text)))
    return spans


def _tidy(text: str) -> str:
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"\s+([,.;:)])", r"\1", text)
    return re.sub(r"\(\s+", "(", text).strip()


def edit_text(text: str, edit: TextEdit) -> str:
    """The text after the edit; ``ApplyError`` when the words are not where the edit says."""
    if edit.where == "end":
        body = text.rstrip()
        if edit.remove is not None:
            words = edit.remove
            if not body.endswith(words) or (
                words != "." and not re.search(rf"(?:^|\s){re.escape(words)}$", body)
            ):
                raise ApplyError(f"the text does not end with {words!r}")
            body = body[: len(body) - len(words)].rstrip()
        if edit.add:
            joiner = "" if edit.add[0] in ";,.:" else " "
            body = f"{body}{joiner}{edit.add}"
        return _tidy(body)
    scope = (0, len(text))
    needle = edit.remove if edit.where == "replace" else edit.anchor
    if needle is None:
        raise ApplyError("an edit with nothing to find")
    hits = [m.start() for m in re.finditer(re.escape(needle), text)]
    if edit.sentence is not None and len(hits) != 1:
        spans = sentences(text)
        index = edit.sentence - 1 if edit.sentence > 0 else len(spans) - 1
        if not 0 <= index < len(spans):
            raise ApplyError(f"the text has no sentence {edit.sentence}")
        scope = spans[index]
        hits = [h for h in hits if scope[0] <= h < scope[1]]
    if not hits:
        raise ApplyError(f"{needle!r} does not occur in the text")
    if len(hits) > 1 and not edit.every:
        raise ApplyError(f"{needle!r} occurs {len(hits)} times, and the edit says where only once")
    if edit.where == "after":
        position = hits[0] + len(needle)
        return _tidy(f"{text[:position]} {edit.add}{text[position:]}")
    out = text
    for start in sorted(hits, reverse=True):
        replacement = edit.add or ""
        out = out[:start] + replacement + out[start + len(needle) :]
    return _tidy(out)


def apply_edit(root: Node, target: str, edit: TextEdit, source: str) -> Node:
    path = resolve(root, target, edit=edit)
    old = root.find(path)
    if old is None:
        raise ApplyError(f"no paragraph {path} to edit")
    text = edit_text(old.text, edit)
    heading = old.heading if old.heading and text.startswith(old.heading) else None
    return _replace_at(
        root, path, lambda _: replace(old, text=text, heading=heading, source=source)
    )


# -- from parsed clauses --------------------------------------------------------------------------

# Editorial blocks the codifier maintains, not text a rule's instructions change: the source
# citation ("[T.D. 00-1, 65 FR 13692 ...]") and links to amendments. A derived section leaves them
# out, and a comparison with eCFR ignores them.
EDITORIAL_KINDS = frozenset({"citation", "amendment_link", "trailer"})


def from_clause(clause: Clause, *, source: Callable[[Clause], str] = lambda _: "") -> Node:
    """A ``Node`` tree from a parsed clause tree (an eCFR section, or a section quoted in a rule),
    without editorial blocks. ``source`` names where each node's text came from."""
    children = tuple(
        from_clause(child, source=source)
        for child in clause.children
        if child.kind.value not in EDITORIAL_KINDS
    )
    return Node(
        label=clause.path.rsplit("/", 1)[-1],
        kind=clause.kind.value,
        text=clause.text,
        marker=clause.marker,
        heading=clause.heading,
        level=clause.level,
        source=source(clause),
        attrs=(("elided", "true"),) if clause.attrs.get("elided") else (),
        children=children,
    )


def with_lineages(root: Node, base: Callable[[str], str]) -> Node:
    """Every node's lineage from its path (a baseline: nothing has moved yet)."""

    def visit(node: Node, path: str) -> Node:
        children = tuple(visit(c, f"{path}/{c.label}" if path else c.label) for c in node.children)
        return replace(node, lineage=base(path), children=children)

    return visit(root, "")

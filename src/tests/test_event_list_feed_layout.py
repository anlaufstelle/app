"""The event list uses the feed row layout in its default and custom columns (Refs #3318)."""

import functools
import re
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Event, LegalHold, PersonalListColumns
from tests.test_a11y_board_navigation import TreeParser, find

pytestmark = pytest.mark.django_db


def classes(node):
    return set(node.get("class", "").split())


def page(client, user, name="core:event_list", params=None):
    client.force_login(user)
    response = client.get(reverse(name), params or {})
    assert response.status_code == 200
    return TreeParser(response.content.decode()).root


def rows_of(root):
    return [node for node in root.iter("div") if node.get("data-testid") == "event-list-row"]


def texts(node, skip):
    """Text of ``node`` and its descendants, leaving out every subtree ``skip`` accepts."""
    if skip(node):
        return ""
    return " ".join([node.text or "", *(texts(child, skip) for child in node)])


def normalized(text):
    return " ".join(text.split())


def visible_text(node):
    """Text a sighted user reads: screen-reader-only subtrees left out."""
    return normalized(texts(node, lambda n: "sr-only" in classes(n)))


def test_select_id_and_card_share_one_row_in_focus_order(client, lead_user, sample_event):
    rows = rows_of(page(client, lead_user))
    assert len(rows) == 1
    assert {"event-list-row", "event-list-row-bulk"} <= classes(rows[0])
    select, identifier, card = list(rows[0])
    assert classes(select) == {"event-list-select"}
    assert [n.get("value") for n in select.iter("input")] == [str(sample_event.pk)]
    assert classes(identifier) == {"event-list-id"}
    assert [n.get("href") for n in identifier.iter("a")] == [reverse("core:event_detail", args=[sample_event.pk])]
    assert classes(card) == {"event-list-card"}
    assert find(card, "data-testid", "event-card-toggle").get("aria-controls") == f"event-detail-{sample_event.pk}"


def test_row_without_bulk_actions_reserves_no_select_column(client, lead_user, sample_event, monkeypatch):
    monkeypatch.setattr("core.templatetags.list_bulk_tags.bulk_actions", lambda user, kind: [])
    (row,) = rows_of(page(client, lead_user))
    assert "event-list-row-bulk" not in classes(row)
    assert [classes(child) for child in row] == [{"event-list-id"}, {"event-list-card"}]


@pytest.mark.parametrize("bulk", [True, False])
def test_heading_uses_the_row_grid_including_the_id_sort_link(client, lead_user, sample_event, monkeypatch, bulk):
    if not bulk:
        monkeypatch.setattr("core.templatetags.list_bulk_tags.bulk_actions", lambda user, kind: [])
    root = page(client, lead_user)
    (heading,) = list(find(root, "data-event-columns", ""))
    assert "event-list-row" in classes(heading)
    assert ("event-list-row-bulk" in classes(heading)) is bulk
    cells = list(heading)
    expected = [{"event-list-select"}] if bulk else []
    assert [classes(cell) for cell in cells[:-1]] == [*expected, {"event-list-id"}]
    assert [n.get("data-testid") for n in cells[-2].iter("a")] == ["list-sort-header"]
    assert "feed-row-header" in classes(cells[-1])


HOLD_TEXT = "Aufbewahrungssperre (Legal Hold) · Schreibgeschützt"


@pytest.mark.parametrize("params", [{}, {"sort": "-own:base:occurred_at"}], ids=["day-groups", "sorted"])
def test_legal_hold_status_sits_inside_the_collapsed_row(client, lead_user, admin_user, sample_event, params):
    free = Event.objects.create(
        facility=sample_event.facility, document_type=sample_event.document_type, occurred_at=timezone.now()
    )
    LegalHold.objects.create(
        facility=sample_event.facility,
        target_type="Event",
        target_id=sample_event.pk,
        created_by=admin_user,
        reason="layout test",
    )
    root = page(client, lead_user, params=params)
    cascade = Cascade(root)
    rows = rows_of(root)
    assert len(rows) == 2
    for row in rows:
        card = list(row)[-1]
        feed_row = next(iter(card))
        toggle, details = list(feed_row)
        assert toggle.tag == "button"
        assert details.get("id") == toggle.get("aria-controls")
        statuses = [n for n in row.iter() if n.get("data-testid") == "legal-hold-status"]
        if toggle.get("aria-controls") == f"event-detail-{free.pk}":
            assert statuses == []
            assert "Aufbewahrungssperre" not in (toggle.get("aria-label") or "")
            continue
        (status,) = statuses
        column = find(toggle, "data-feed-column", "details")
        (wrapper,) = [n for n in column if "event-list-hold" in classes(n)]
        assert status in list(wrapper.iter())
        assert normalized("".join(status.itertext())) == HOLD_TEXT
        # The second line shows a short marker; the full status stays in the accessible name.
        assert visible_text(wrapper) == "Legal Hold"
        assert "sr-only" in classes(status)
        for width in WIDTHS:
            name = cascade.accessible_name(toggle, width)
            assert HOLD_TEXT in name, (width, name)
            for text in (sample_event.document_type.name, str(sample_event.created_by)):
                assert text in name, (width, text, name)


@pytest.mark.parametrize("params", [{}, {"sort": "own:base:created_by"}], ids=["day-groups", "by-author"])
@pytest.mark.parametrize("anonymous", [False, True], ids=["identified", "anonymous"])
def test_recorded_by_name_is_in_the_row_whatever_the_sorting(client, lead_user, sample_event, params, anonymous):
    """Refs #3318: at every width the name is shown or screen-reader-only, never removed.

    An anonymous contact shows the muted "Anonym" in the person column instead of a pseudonym.
    """
    person = "Anonym" if anonymous else sample_event.client.pseudonym
    if anonymous:
        Event.objects.filter(pk=sample_event.pk).update(client=None, is_anonymous=True)
    root = page(client, lead_user, params=params)
    cascade = Cascade(root)
    (row,) = rows_of(root)
    toggle = find(row, "data-testid", "event-card-toggle")
    assert visible_text(find(toggle, "data-feed-column", "person")) == person
    by = find(toggle, "data-feed-column", "by")
    (name, chevron) = list(by)
    assert normalized(name.text) == str(sample_event.created_by)
    assert name.get("aria-hidden") is None
    assert chevron.get("aria-hidden") == "true"
    for width in WIDTHS:
        assert cascade.rendered(name, width), width
        accessible = cascade.accessible_name(toggle, width)
        assert str(sample_event.created_by) in accessible, (width, accessible)
        assert person in accessible, (width, accessible)
    # Below md the shared feed rule removes the name; the event list rule must win there.
    for width in (767, 640, 639, 390, 320):
        assert cascade.specified(name, "display", width) == ("block", NAME), width


def test_timeline_keeps_the_shared_rule_that_removes_the_name_below_md(client, lead_user, sample_event):
    """Refs #3318: the feed rule the event list overrides is unchanged for the timeline."""
    root = page(client, lead_user, "core:zeitstrom_feed_partial", {"time_filter": "all"})
    cascade = Cascade(root)
    toggle = find(root, "data-testid", "event-card-toggle")
    (name, _) = list(find(toggle, "data-feed-column", "by"))
    assert normalized(name.text) == str(sample_event.created_by)
    for width in (767, 640, 390, 320):
        assert cascade.specified(name, "display", width) == ("none", SHARED_NAME), width
        assert str(sample_event.created_by) not in normalized(cascade.rendered_text(toggle, width)), width
    for width in (768, 1280):
        assert cascade.specified(name, "display", width) == ("inline", SHARED_NAME), width


def test_long_unbroken_detail_values_wrap_in_the_event_list(client, lead_user, sample_event):
    (row,) = rows_of(page(client, lead_user))
    details = find(row, "id", f"event-detail-{sample_event.pk}")
    assert "event-list-details" in classes(next(iter(details)))
    assert rule(".event-list-details")["overflow-wrap"] == "anywhere"


def test_custom_columns_keep_order_and_carry_feed_roles(client, staff_user, facility, sample_event):
    keys = [
        "own:base:created_by",
        "client:base:pseudonym",
        "own:base:id",
        "own:base:document_type",
        "own:base:occurred_at",
    ]
    PersonalListColumns.objects.create(facility=facility, owner=staff_user, list_kind="events", columns=keys)
    root = page(client, staff_user)
    table = find(root, "data-testid", "custom-list-columns").find("table")
    assert "event-feed-table" in classes(table)
    row = find(table, "data-testid", "column-row")
    data_cells = [cell for cell in row if cell.get("data-label") and cell.get("data-label") != "Aktionen"]
    assert [cell.get("data-feed-column") for cell in data_cells] == ["by", "person", None, "type", "time"]


def test_other_lists_do_not_take_the_event_feed_table(client, staff_user, facility, client_identified):
    PersonalListColumns.objects.create(
        facility=facility, owner=staff_user, list_kind="clients", columns=["own:base:pseudonym"]
    )
    root = page(client, staff_user, "core:client_list")
    table = find(root, "data-testid", "custom-list-columns").find("table")
    assert "event-feed-table" not in classes(table)
    assert not [n for n in table.iter() if n.get("data-feed-column")]


@pytest.mark.parametrize("name", ["core:zeitstrom_feed_partial", "core:search"])
def test_other_feeds_keep_their_own_row_markup(client, lead_user, admin_user, sample_event, name):
    Event.objects.filter(pk=sample_event.pk).update(search_text="LAYOUT_NEEDLE")
    LegalHold.objects.create(
        facility=sample_event.facility,
        target_type="Event",
        target_id=sample_event.pk,
        created_by=admin_user,
        reason="layout test",
    )
    params = {"q": "LAYOUT_NEEDLE", "type": "event"} if name == "core:search" else {"time_filter": "all"}
    root = page(client, lead_user, name, params)
    assert find(root, "data-testid", "event-card-toggle") is not None
    assert not [n for n in root.iter() if any(c.startswith("event-list-") for c in classes(n))]


# --- CSS guards (#3318) -----------------------------------------------------
# pytest renders no layout; these guards pin the CSS rules only. Widths, line counts and
# overflow are measured in a real browser by the E2E layout checks, not here.

CSS = (Path(__file__).resolve().parents[2] / "src/static/css/input.css").read_text()
# Layout of base.html from md: sidebar ``md:ml-60`` and page padding ``md:px-8``.
SIDEBAR, PAGE_PADDING = 240, 2 * 32
WIDE = "(min-width: 70rem) and (min-width: 1120px)"
TWO_LINES = "(width < 70rem), (width < 1120px)"
NARROW_DESKTOP = "(min-width: 48rem) and (width < 70rem), (min-width: 48rem) and (width < 1120px)"
SIDE_BY_SIDE = "(min-width: 40rem)"
PHONE = "(width < 40rem)"
MOBILE = "(width < 48rem)"


def css_rules(text=CSS):
    """(media conditions, selector, declarations) of every style rule; @apply lines are kept as text."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    rules, stack, buffer = [], [], ""
    for char in text:
        if char == "{":
            stack.append(buffer.rsplit(";", 1)[-1].strip())
            buffer = ""
        elif char == "}":
            selector = stack.pop()
            if not selector.startswith("@"):
                media = tuple(s.removeprefix("@media").strip() for s in stack if s.startswith("@media"))
                declarations = {}
                for part in buffer.split(";"):
                    if ":" in part and not part.strip().startswith("@"):
                        name, value = part.split(":", 1)
                        declarations[name.strip()] = " ".join(value.split())
                for single in selector.split(","):
                    rules.append((media, " ".join(single.split()), declarations))
            buffer = ""
        else:
            buffer += char
    return rules


def rule(selector, media=()):
    found = [decl for m, s, decl in css_rules() if s == selector and m == media]
    assert found, (selector, media)
    merged = {}
    for decl in found:
        merged.update(decl)
    return merged


def specificity(selector):
    """(ids, classes/attributes/pseudo-classes, elements) of a selector, as the cascade counts them.

    :where() counts zero; :not(), :is() and :has() count their most specific argument.
    """
    total = (0, 0, 0)
    for _, compound in parse_selector(selector):
        for kind, name, argument in compound_parts(compound):
            if kind == "pseudo" and name in ("not", "is", "has"):
                part = max(specificity(single) for single in split_top(argument, ","))
            elif kind == "pseudo" and name == "where":
                part = (0, 0, 0)
            else:
                part = {"id": (1, 0, 0), "class": (0, 1, 0), "attr": (0, 1, 0), "pseudo": (0, 1, 0)}.get(
                    kind, (0, 0, 0 if name == "*" else 1)
                )
            total = tuple(a + b for a, b in zip(total, part, strict=True))
    return total


def px(track):
    return int(track.removesuffix("px"))


# --- What the cascade removes at a width (#3318) -----------------------------
# Screen readers skip content that CSS removes with ``display: none`` or ``visibility: hidden``.
# ``Cascade`` resolves both properties for rendered markup from input.css: declarations, @apply
# utilities and the utility classes in the markup, with media queries, breakpoint variants,
# layers, !important, specificity and source order. It knows the syntax input.css uses for
# these two properties and fails loudly on anything else instead of guessing. A utility class,
# in the markup or behind @apply, must be one of the display or visibility utilities below, a
# class that input.css styles itself, or listed as harmless; every other one is an error,
# arbitrary properties such as ``[display:none]`` included.

WIDTHS = (1280, 1120, 1119, 900, 768, 767, 640, 639, 390, 320)
REM = 16
BREAKPOINTS = {"sm": 40 * REM, "md": 48 * REM, "lg": 64 * REM, "xl": 80 * REM, "2xl": 96 * REM}
LAYERS = {"base": 1, "components": 2, "utilities": 3}
UNLAYERED, INLINE_STYLE = 4, 5
DISPLAY_UTILITIES = ("block", "inline", "inline-block", "flex", "inline-flex", "grid", "inline-grid", "contents")
DISPLAY_UTILITIES += (
    "flow-root",
    "list-item",
    "table",
    "table-row",
    "table-cell",
    "table-header-group",
    "table-row-group",
)
UTILITY_VALUES = {
    "display": {"hidden": "none", **{name: name for name in DISPLAY_UTILITIES}},
    "visibility": {"visible": "visible", "invisible": "hidden", "collapse": "collapse"},
}
# Utilities that set neither display nor visibility. Extend only after checking the generated CSS;
# ``line-clamp-*``, for example, sets display and does not belong here.
HARMLESS_UTILITIES = {
    "[overflow-anchor:none]",
    "absolute",
    "align-top",
    "border",
    "break-words",
    "fixed",
    "flex-1",
    "flex-auto",
    "flex-wrap",
    "font-bold",
    "font-medium",
    "font-mono",
    "font-normal",
    "font-semibold",
    "grow",
    "italic",
    "line-through",
    "list-decimal",
    "list-disc",
    "list-none",
    "no-underline",
    "normal-case",
    "order-last",
    "outline",
    "outline-hidden",
    "relative",
    "rounded",
    "select-none",
    "self-end",
    "self-stretch",
    "shadow",
    "shrink-0",
    "sr-only",
    "static",
    "sticky",
    "tabular-nums",
    "transition",
    "truncate",
    "underline",
    "uppercase",
    "wrap-anywhere",
}
HARMLESS_UTILITY_FAMILIES = re.compile(
    r"-?(basis|bg|border|bottom|col-span|col-start|cursor|divide|duration|flex|focus-visible:outline|gap|grid-cols|grow|h|inset|items|justify|leading|left"
    r"|m|max-h|max-w|mb|min-h|min-w|ml|mr|mt|mx|my|opacity|outline|overflow|p|pb|pl|pr|place-items|pt|px|py|ring|rounded|right|rotate|row-span|row-start"
    r"|scroll-mt|shadow|size|space-y|text|top|tracking|transition|underline-offset|w|whitespace|z)-.+"
)
# Classes in the markup that only name an element: no utility and no rule in input.css.
MARKER_CLASSES = {"feed-row", "client-list", "group", "proposal-card", "time-filter-tab"}
# A page as rendered: no pointer or focus, light scheme, scripting on; tests of the printout set MEDIUM.
MEDIUM = "screen"
INACTIVE_VARIANTS = {"hover", "focus", "focus-visible", "focus-within", "active", "group-hover", "dark"}
INACTIVE_PSEUDO_CLASSES = {"hover", "focus", "focus-visible", "focus-within", "active"}
INACTIVE_MEDIA = {"(scripting: none)", "(prefers-color-scheme: dark)", "(prefers-reduced-motion: reduce)"}


def split_top(text, separator):
    """``text`` split at ``separator`` outside brackets, parentheses and quotes."""
    parts, current, depth, quote = [], "", 0, None
    for char in text:
        if quote:
            quote = None if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif char == separator and depth == 0:
            parts.append(current.strip())
            current = ""
            continue
        current += char
    return [*parts, current.strip()]


def parse_selector(selector):
    """[(combinator, compound)] left to right; a relative selector may start with a combinator."""
    steps, pending, compound, depth, quote = [], None, "", 0, None
    for char in selector.strip():
        if quote:
            quote = None if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif depth == 0 and char in " >+~":
            if compound:
                steps.append((pending, compound))
                compound, pending = "", " "
            if char != " ":
                pending = char
            continue
        compound += char
    steps.append((pending, compound))
    return steps


def compound_parts(compound):
    """(kind, name, argument) of each simple selector of a compound selector."""
    tag = re.match(r"[a-z][\w-]*|\*", compound)
    parts, index = ([("tag", tag[0], None)], tag.end()) if tag else ([], 0)
    while index < len(compound):
        if compound[index] == "[":
            end = compound.index("]", index)
            parts.append(("attr", compound[index + 1 : end], None))
            index = end + 1
            continue
        prefix = "::" if compound.startswith("::", index) else compound[index]
        kind = {"::": "element", ":": "pseudo", ".": "class", "#": "id"}.get(prefix)
        name = re.match(r"[\w-]+", compound[index + len(prefix) :])
        assert kind and name, f"unsupported selector {compound!r}"
        index += len(prefix) + name.end()
        argument = None
        if compound.startswith("(", index):
            depth, end = 0, index
            for end in range(index, len(compound)):
                depth += {"(": 1, ")": -1}.get(compound[end], 0)
                if depth == 0:
                    break
            argument, index = compound[index + 1 : end], end + 1
        parts.append((kind, name[0], argument))
    return parts


def variant_state(variant, width):
    """(holds at ``width``, sort rank) of a Tailwind variant on a page as rendered."""
    if variant in BREAKPOINTS:
        return width >= BREAKPOINTS[variant], 10 + list(BREAKPOINTS).index(variant)
    if variant.removeprefix("max-") in BREAKPOINTS:
        name = variant.removeprefix("max-")
        return width < BREAKPOINTS[name], 1 + list(reversed(BREAKPOINTS)).index(name)
    if variant == "print":
        return MEDIUM == "print", 20
    assert variant in INACTIVE_VARIANTS, f"unknown variant {variant!r}"
    return False, 0


@functools.cache
def styled_classes():
    """Classes named in a selector of input.css; their rules are resolved as declarations."""
    selectors = [prelude for _, prelude, _, _ in css_blocks() if not prelude.startswith("@")]
    return {name for selector in selectors for name in re.findall(r"\.([a-zA-Z_][\w-]*)", selector)}


def utility(token, prop):
    """(variants, important, value) of a utility class that sets ``prop``.

    None for a class known not to set it; any other class is an error.
    """
    *variants, name = split_top(token, ":")
    bare = name.strip("!")
    value = UTILITY_VALUES[prop].get(bare)
    if value is not None:
        return variants, name.startswith("!") or name.endswith("!"), value
    known = (
        any(bare in values for values in UTILITY_VALUES.values())
        or bare in HARMLESS_UTILITIES
        or bare in MARKER_CLASSES
        or bare in styled_classes()
        or HARMLESS_UTILITY_FAMILIES.fullmatch(bare)
    )
    assert known, f"unknown utility {token!r}: it may set display or visibility"
    return None


def media_holds(query, width):
    def condition(text):
        if text in ("screen", "print", "all"):
            return text in (MEDIUM, "all")
        if text in INACTIVE_MEDIA:
            return False
        match = re.fullmatch(r"\((min|max)-width:\s*([\d.]+)(px|rem)\)", text) or re.fullmatch(
            r"\((width)\s*([<>]=?)\s*([\d.]+)(px|rem)\)", text
        )
        assert match, f"unknown media condition {text!r}"
        *kind, number, unit = match.groups()
        limit = float(number) * (REM if unit == "rem" else 1)
        operator = {"min": ">=", "max": "<="}.get(kind[0]) or kind[1]
        return {"<": width < limit, "<=": width <= limit, ">": width > limit, ">=": width >= limit}[operator]

    return any(
        all(condition(part.strip()) for part in re.split(r"\s+and\s+", alternative))
        for alternative in split_top(query, ",")
    )


def css_blocks(text=CSS):
    """(enclosing preludes, prelude, body without nested blocks, position) of every block."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    frames, blocks, quote = [["", "", "", 0]], [], None  # prelude, body, pending text, position
    for position, char in enumerate(text):
        frame = frames[-1]
        if quote or char in "\"'":
            quote = None if char == quote else (quote or char)
            frame[2] += char
        elif char == "{":
            frames.append([frame[2].strip(), "", "", position])
            frame[2] = ""
        elif char == "}":
            frames.pop()
            blocks.append(([f[0] for f in frames[1:]], frame[0], frame[1] + frame[2], frame[3]))
            frames[-1][2] = ""
        elif char == ";":
            frame[1] += frame[2] + ";"
            frame[2] = ""
        else:
            frame[2] += char
    return blocks


@functools.cache
def cascade_entries(prop):
    """(layer, media, selector, variants, important, value, order) of every rule setting ``prop``."""
    entries = []
    for enclosing, prelude, body, position in css_blocks():
        if prelude.startswith("@") or any(e.startswith("@keyframes") for e in enclosing):
            continue
        found = []
        for index, part in enumerate(p.strip() for p in body.split(";")):
            if part.startswith("@apply "):
                found += [(index, *u) for u in (utility(t, prop) for t in part.split()[1:]) if u]
            elif part.split(":", 1)[0].strip() == prop:
                value = part.split(":", 1)[1].strip()
                found.append((index, [], value.endswith("!important"), value.removesuffix("!important").strip()))
        if not found:
            continue
        unsupported = [e for e in enclosing if not e.startswith(("@layer ", "@media "))]
        assert not unsupported, f"{prop} in an unsupported context: {unsupported} {prelude}"
        layers = [LAYERS[e.removeprefix("@layer ").strip()] for e in enclosing if e.startswith("@layer ")]
        media = tuple(e.removeprefix("@media ").strip() for e in enclosing if e.startswith("@media "))
        for selector in split_top(prelude, ","):
            for index, variants, important, value in found:
                rank = max([variant_state(v, 0)[1] for v in variants], default=0)
                order = (position, rank, index)
                entries.append(((layers or [UNLAYERED])[-1], media, selector, variants, important, value, order))
    return entries


class Cascade:
    """``display`` and ``visibility`` of rendered markup at a viewport width."""

    def __init__(self, root):
        self.root = root
        self.parents = {child: parent for parent in root.iter() for child in parent}

    def matches(self, selector, node):
        steps = parse_selector(selector)
        return self._match(steps, len(steps) - 1, node)

    def _match(self, steps, index, node):
        combinator, compound = steps[index]
        if node is None or node is self.root or not self._compound(compound, node):
            return False
        if index == 0:
            return True
        parent = self.parents.get(node)
        if combinator == ">":
            return self._match(steps, index - 1, parent)
        if combinator == " ":
            while parent is not None:
                if self._match(steps, index - 1, parent):
                    return True
                parent = self.parents.get(parent)
            return False
        before = list(parent)[: list(parent).index(node)]
        if combinator == "+":
            return bool(before) and self._match(steps, index - 1, before[-1])
        assert combinator == "~", combinator
        return any(self._match(steps, index - 1, sibling) for sibling in before)

    def _compound(self, compound, node):
        if not isinstance(compound, str):
            return node is compound  # anchor of a relative selector
        for kind, name, argument in compound_parts(compound):
            if kind == "tag":
                holds = name in ("*", node.tag)
            elif kind == "class":
                holds = name in classes(node)
            elif kind == "id":
                holds = node.get("id") == name
            elif kind == "attr":
                attribute = re.fullmatch(r'([\w-]+)(?:(~?=)"?([^"]*)"?)?', name)
                assert attribute, f"unsupported attribute selector [{name}]"
                key, operator, value = attribute.groups()
                actual = node.get(key)
                holds = actual is not None and (
                    operator is None or (actual == value if operator == "=" else value in actual.split())
                )
            elif kind == "element":
                holds = False  # a pseudo-element styles a generated box, not the element
            elif name == "not":
                holds = not any(self.matches(single, node) for single in split_top(argument, ","))
            elif name in ("is", "where"):
                holds = any(self.matches(single, node) for single in split_top(argument, ","))
            elif name == "has":
                holds = any(self._has(single, node) for single in split_top(argument, ","))
            elif name == "empty":
                holds = not len(node) and not (node.text or "").strip()
            elif name == "checked":
                holds = self._chosen(node) if node.tag == "option" else node.get("checked") is not None
            else:
                assert name in INACTIVE_PSEUDO_CLASSES, f"unsupported pseudo-class :{name}"
                holds = False
            if not holds:
                return False
        return True

    def _chosen(self, option):
        """Whether a select with one choice shows ``option``: the last one marked as selected, else the first."""
        select = self.parents[option]
        while select.tag != "select":
            select = self.parents[select]
        options = list(select.iter("option"))
        return option is ([node for node in options if node.get("selected") is not None] or options[:1])[-1]

    def _relative(self, relative, anchor, node):
        """Whether ``node`` matches a selector relative to ``anchor`` (``> a``, ``a b``)."""
        steps = parse_selector(relative)
        assert steps[0][0] in (None, " ", ">"), relative
        steps = [(None, anchor), (steps[0][0] or " ", steps[0][1]), *steps[1:]]
        return self._match(steps, len(steps) - 1, node)

    def _has(self, relative, anchor):
        return any(self._relative(relative, anchor, node) for node in anchor.iter() if node is not anchor)

    def _utilities(self, node, prop, width):
        """Utility classes of ``node`` and arbitrary descendant variants (``[&_a]:``) of its ancestors."""
        owner = node
        while owner is not None and owner is not self.root:
            for token in classes(owner):
                found = utility(token, prop)
                if not found:
                    continue
                variants, important, value = found
                scoped = [v for v in variants if v.startswith("[")]
                plain = [v for v in variants if not v.startswith("[")]
                extra = (0, 0, 0)
                if scoped:
                    (variant,) = scoped
                    assert variant.startswith("[&") and variant[2:3] in ("_", ">"), f"unsupported variant {variant!r}"
                    relative = variant[2:-1].replace("_", " ")
                    if owner is node or not self._relative(relative, owner, node):
                        continue
                    extra = specificity(relative)
                elif owner is not node:
                    continue
                if all(variant_state(v, width)[0] for v in plain):
                    rank = max([variant_state(v, width)[1] for v in plain], default=0)
                    weight = tuple(a + b for a, b in zip((0, 1, 0), extra, strict=True))
                    yield important, weight, rank, value, token
            owner = self.parents.get(owner)

    def specified(self, node, prop, width):
        """(value, source) that wins the cascade for ``prop`` on ``node`` at ``width``, else None."""
        candidates = []
        for layer, media, selector, variants, important, value, order in cascade_entries(prop):
            if all(media_holds(m, width) for m in media) and all(variant_state(v, width)[0] for v in variants):
                if self.matches(selector, node):
                    key = (important, -layer if important else layer, specificity(selector), order)
                    candidates.append((key, value, selector))
        layer = LAYERS["utilities"]
        for important, weight, rank, value, token in self._utilities(node, prop, width):
            key = (important, -layer if important else layer, weight, (len(CSS), rank, 0))
            candidates.append((key, value, token))
        for declaration in node.get("style", "").split(";"):
            name, _, value = declaration.partition(":")
            if name.strip() == prop:
                important = "!important" in value
                key = (important, INLINE_STYLE, (0, 0, 0), (0,))
                candidates.append((key, value.replace("!important", "").strip(), "style"))
        if prop == "display" and node.get("hidden") is not None:
            # Tailwind's preflight: ``[hidden]:where(:not([hidden="until-found"])) { display: none !important }``.
            candidates.append(((True, -LAYERS["base"], (0, 1, 0), (0,)), "none", "[hidden]"))
        if not candidates:
            return None
        _, value, source = max(candidates, key=lambda candidate: candidate[0])
        return value, source

    def display(self, node, width):
        return (self.specified(node, "display", width) or ("inline",))[0]

    def visibility(self, node, width):
        """Inherited: the nearest specified value of the node or an ancestor."""
        while node is not None and node is not self.root:
            value = (self.specified(node, "visibility", width) or ("inherit",))[0]
            if value not in ("inherit", "unset"):
                return "visible" if value == "initial" else value
            node = self.parents.get(node)
        return "visible"

    def rendered(self, node, width):
        """``node`` and all its ancestors take part in layout at ``width``."""
        while node is not None and node is not self.root:
            if self.display(node, width) == "none":
                return False
            node = self.parents.get(node)
        return True

    def rendered_text(self, node, width):
        """Text of ``node`` that is laid out at ``width`` and not ``aria-hidden``."""
        if node.get("aria-hidden") == "true" or self.display(node, width) == "none":
            return ""
        own = (node.text or "") if self.visibility(node, width) == "visible" else ""
        return " ".join([own, *(self.rendered_text(child, width) for child in node)])

    def accessible_name(self, button, width):
        """``aria-label`` or else the button's rendered text, as screen readers compute it at ``width``."""
        assert self.rendered(button, width), width
        return button.get("aria-label") or normalized(self.rendered_text(button, width))


@pytest.mark.parametrize(
    "token",
    [
        "[display:none]",
        "md:[display:none]",
        "![display:none]",
        "[visibility:hidden]",
        "max-md:[&_span]:[display:none]",
        "[all:unset]",
        "line-clamp-2",
        "inline-table",
        "unheard-of-utility",
    ],
)
@pytest.mark.parametrize("prop", ["display", "visibility"])
def test_cascade_rejects_utilities_it_cannot_resolve(token, prop):
    """Refs #3318: a class that may remove content is an error, not a class without effect."""
    root = TreeParser(f'<div class="p-3 {token}"><span class="text-sm">Name</span></div>').root
    name = next(root.iter("span"))
    with pytest.raises(AssertionError, match=re.escape(f"unknown utility {token!r}")):
        Cascade(root).specified(name, prop, 390)


def test_one_line_grid_starts_only_where_its_tracks_fit():
    """Refs #3318: from 768 px the sidebar leaves too little room for one line."""
    heading = rule(".event-list-heading")
    assert heading["display"] == "none"
    assert rule(".event-list-heading", (WIDE,))["display"] == "block"
    tracks = rule(".event-list-row .feed-row-header", (WIDE,))["grid-template-columns"]
    tracks = re.sub(r"minmax\(0,(\d+px)\)", r"\1", tracks).split()
    assert tracks.count("minmax(0,1fr)") == 1
    fixed = sum(px(track) for track in tracks if track.endswith("px"))
    gaps, padding_right, select, identifier, frame = 12 * (len(tracks) - 1), 14, 44, 72, 2
    details = 1120 - SIDEBAR - PAGE_PADDING - frame - select - identifier - fixed - gaps - padding_right
    assert details >= 160, details
    for media, selector, _ in css_rules():
        if selector.startswith(".event-list-"):
            assert not any("px" in query for query in media if query not in (WIDE, TWO_LINES, NARROW_DESKTOP))
            if any("min-width: 48rem" in query for query in media):
                assert media == (NARROW_DESKTOP,), (media, selector)


def test_select_and_id_never_take_a_line_of_their_own():
    """Refs #3318: side by side from 640 px; below, one 44 px target beside each of the two lines."""
    assert (
        rule(".event-list-row-bulk", (SIDE_BY_SIDE,))["grid-template-columns"]
        == "max(44px,2.75rem) 4.5rem minmax(0,1fr)"
    )
    assert rule(".event-list-row-bulk > .event-list-id", (SIDE_BY_SIDE,)) == {
        "grid-column-start": "2",
        "grid-row-start": "1",
    }
    assert rule(".event-list-row-bulk > .event-list-card", (SIDE_BY_SIDE,)) == {
        "grid-column-start": "3",
        "grid-row": "1 / span 1",
    }
    phone = rule(".event-list-row-bulk .feed-row-header", (PHONE,))
    assert phone["grid-template-rows"] == "repeat(2,minmax(44px,auto))"
    assert phone["padding-top"] == phone["padding-bottom"] == "0"
    # The narrowest width with sidebar still leaves the two-line card room for type and person.
    card = 768 - SIDEBAR - PAGE_PADDING - 2 - 44 - 72
    tracks = rule(".event-list-card .feed-row-header", (TWO_LINES,))["grid-template-columns"].split()
    fr_tracks = (card - 14 - sum(px(t) for t in tracks if t.endswith("px")) - 8 * (len(tracks) - 1)) / 2
    assert fr_tracks >= 100, fr_tracks


def test_narrow_desktop_keeps_the_two_line_feed_and_the_sort_select():
    assert rule(".event-list-card .feed-row-header", (TWO_LINES,))["grid-template-columns"] == (
        "3px 44px minmax(0,1fr) minmax(0,1fr) 16px"
    )
    assert rule(".event-list-card .feed-row-details", (NARROW_DESKTOP,)) == {
        "grid-column": "2 / span 2",
        "grid-row-start": "2",
    }
    assert rule(".event-list-card .feed-row-edge", (TWO_LINES,))["grid-row"] == "span 2 / span 2"
    select = rule("[data-list-frame]:has(.event-list-heading) [data-list-sort-select]", (TWO_LINES,))
    assert select["display"] == "block"


BY = ".event-list-card .feed-row-header > .feed-row-by"
NAME = '.event-list-card .feed-row-by > :not([aria-hidden="true"])'
SHARED_NAME = '.feed-row-by > :not([aria-hidden="true"])'


def test_recorded_by_shows_under_the_person_and_stays_accessible_on_phones():
    """Refs #3318: the name keeps a cell of the two-line grid; phones keep it for screen readers."""
    assert rule(BY, (NARROW_DESKTOP,))["display"] == "contents"
    name = rule(NAME, (NARROW_DESKTOP,))
    assert (name["display"], name["grid-column-start"], name["grid-row-start"]) == ("block", "4", "2")
    assert name["text-align"] == "right"
    chevron = rule('.event-list-card .feed-row-by > [aria-hidden="true"]', (NARROW_DESKTOP,))
    assert (chevron["grid-column-start"], chevron["grid-row"]) == ("5", "1 / span 2")
    phone = rule(NAME, (MOBILE,))
    # The shared feed rule removes the name below md; screen-reader-only needs it laid out.
    assert phone["display"] == "block"
    assert phone["position"] == "absolute"
    assert phone["clip"] == "rect(0,0,0,0)"
    assert (phone["width"], phone["height"], phone["overflow"]) == ("1px", "1px", "hidden")
    # The overrides must beat the shared feed rules that hide the name below md.
    assert specificity(BY) > specificity("button.feed-row-header .feed-row-by")
    assert specificity(NAME) > specificity(SHARED_NAME)
    for _, selector, declarations in css_rules():
        if selector.startswith(".event-list") and "feed-row-by" in selector:
            assert declarations.get("display") != "none", selector


def test_heading_row_switches_with_the_grid(client, lead_user, sample_event):
    columns = find(page(client, lead_user), "data-event-columns", "")
    (heading,) = list(columns)
    assert classes(columns) == {"event-list-heading"}
    assert "event-list-row" in classes(heading)


def test_recorded_by_starts_at_its_heading_with_the_chevron_apart():
    assert rule(".event-list-row .feed-row-by", (WIDE,))["justify-content"] == "flex-start"
    assert rule('.event-list-row .feed-row-by > [aria-hidden="true"]', (WIDE,))["margin-left"] == "auto"


def test_custom_columns_share_feed_type_sizes_and_insets():
    generic = [s for m, s, d in css_rules() if "event-feed-table" in s and "td" in s and "font-size" in d]
    per_column = [s for s in generic if "data-feed-column" in s]
    assert len(per_column) >= 2
    for selector in set(generic) - set(per_column):
        for column in per_column:
            assert specificity(selector) < specificity(column), (selector, column)
    for column in ("time", "by"):
        assert rule(f'.event-feed-table td[data-feed-column="{column}"]')["font-size"] == "12px"
    sm = (SIDE_BY_SIDE,)
    cell = rule(":where(.event-feed-table > tbody > tr[data-pk] > td)", sm)["padding"].split()
    heading = rule(".event-feed-table > thead > tr > th", sm)
    assert heading["padding-left"] == heading["padding-right"] == cell[1] == "12px"


def test_hold_marker_stays_inline_in_the_second_line():
    """Refs #3318: the short marker opens the details line, it never takes a line of its own."""
    holds = [(media, declarations) for media, selector, declarations in css_rules() if selector == ".event-list-hold"]
    assert holds
    for media, declarations in holds:
        assert declarations.get("display", "inline-flex") == "inline-flex", media
    base = rule(".event-list-hold")
    assert (base["display"], base["white-space"]) == ("inline-flex", "nowrap")
    for _, selector, declarations in css_rules():
        if selector.startswith(".event-list") and "feed-row-details" in selector:
            assert "white-space" not in declarations and "display" not in declarations, selector

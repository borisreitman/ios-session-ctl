"""The UI as the runner reports it: a tree of accessibility elements, made into a list with refs."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from .common import CtlError

REDACTED = "(password)"
TEXT_INPUTS = {"textField", "secureTextField", "searchField", "textView"}
# Kinds of element worth listing even with nothing to say about themselves.
CONTROLS = TEXT_INPUTS | {"button", "switch", "toggle", "slider", "link", "segmentedControl", "picker",
                          "pickerWheel", "stepper", "tab", "menuItem", "datePicker", "alert"}  # fmt: skip
# What is inside these is part of them, and not listed by itself: a button's label, its chevron.
WHOLES = {"button", "link", "cell", "switch", "toggle"}
SCROLLABLE = {"scrollView", "collectionView", "table", "webView"}


@dataclass(eq=False)
class Element:
    type: str  # XCUIElement.ElementType, by its name: button, staticText, textField, ...
    id: str  # the accessibility identifier
    label: str
    value: str
    placeholder: str
    frame: list  # [x, y, width, height], in points
    center: list
    enabled: bool
    selected: bool
    app: str  # the bundle id of the app it is in
    password: bool = False
    parent: "Element | None" = field(repr=False, default=None)
    ref: "str | None" = None

    @property
    def text(self):
        """What it shows: a field's contents, else its label."""
        return self.value if self.type in TEXT_INPUTS else self.label or self.value

    @property
    def editable(self):
        return self.type in TEXT_INPUTS


def parse_tree(tree, app):
    """The elements of the runner's tree, in document order. `parent` links give the tree."""
    elements = []

    def walk(node, parent):
        x, y, w, h = (list(node.get("frame", [])) + [0, 0, 0, 0])[:4]
        kind = node.get("type", "other")
        password = kind == "secureTextField"
        value = str(node.get("value", ""))
        if password and value:
            value = REDACTED
        placeholder = str(node.get("placeholder", ""))
        if kind in TEXT_INPUTS and value == placeholder:
            value = ""  # some fields report their placeholder as their value
        element = Element(
            type=kind, id=str(node.get("id", "")), label=str(node.get("label", "")), value=value, placeholder=placeholder,
            frame=[x, y, w, h], center=[_whole(x + w / 2), _whole(y + h / 2)], enabled=node.get("enabled", True),
            selected=bool(node.get("selected")), app=app, password=password, parent=parent,
        )  # fmt: skip
        elements.append(element)
        for child in node.get("children", []):
            walk(child, element)

    if tree:
        walk(tree, None)
    return elements


def _whole(number):
    return int(number + 0.5) if number >= 0 else -int(-number + 0.5)


def _on_screen(e, screen):
    x, y, w, h = e.frame
    return w > 0 and h > 0 and x + w > 0 and y + h > 0 and (not screen or (x < screen[2] and y < screen[3]))


def _interesting(e, screen):
    if not _on_screen(e, screen) or e.type in ("application", "window", "keyboard"):
        return False
    if e.type == "other" and e.label.startswith(("Vertical scroll bar", "Horizontal scroll bar")):
        return False
    if any(p.type in WHOLES and (p.label or p.id) for p in _ancestors(e)):
        return False
    return bool(e.id or e.label or e.value or e.placeholder or e.type in CONTROLS or e.type in SCROLLABLE)


def _ancestors(e):
    p = e.parent
    while p:
        yield p
        p = p.parent


def _keyboard_parts(elements, keyboard):
    """What the keyboard's window holds at its height: the keys, the suggestions above them, the dictation button.
    A bar the app adds above the keyboard, with a Done button say, stays."""
    if not keyboard:
        return set()
    board = next((e for e in elements if e.type == "keyboard"), None)
    window = next((p for p in _ancestors(board) if p.type == "window"), None) if board else None
    if not window:
        return set()
    top = keyboard[1] - 50  # the bar of suggestions is above the keys
    return {id(e) for e in elements if e.frame[1] >= top and (window in _ancestors(e) or e.id in KEYBOARD_IDS)}


KEYBOARD_IDS = {"inputView", "SystemInputAssistantView", "CenterPageView", "dictation"}


def is_ref(value):
    return bool(re.fullmatch(r"e[0-9]+", value))


def describe_element(e):
    """The compact, printable form of an element."""
    named = (("ref", e.ref), ("id", e.id), ("label", e.label), ("value", e.value), ("placeholder", e.placeholder))
    out = {key: value for key, value in named if value}
    out["type"] = e.type
    flags = [name for name, on in (("selected", e.selected), ("disabled", not e.enabled), ("editable", e.editable)) if on]
    if flags:
        out["flags"] = flags
    out["center"] = e.center
    out["frame"] = e.frame
    if e.app:
        out["app"] = e.app
    return out


def is_element(target):
    """An element, or its printed form (which, unlike other targets, has a frame)."""
    return isinstance(target, Element) or (isinstance(target, Mapping) and "frame" in target)


def ref_of(element):
    return element.ref if isinstance(element, Element) else element.get("ref")


def signature(element):
    """What makes a ref still point at the same thing. The printed form leaves empty fields out."""
    e = describe_element(element) if isinstance(element, Element) else element
    parts = [e.get("type"), e.get("id") or "", e.get("label") or "", [round(v) for v in e["frame"]]]
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def expect(element):
    """What the runner checks is still there before it taps: the element's kind, identity and frame."""
    return {"type": element.type, "id": element.id, "label": element.label, "frame": element.frame}


def parse_target(target):
    if isinstance(target, (Element, Mapping)):
        return target
    s = str(target)
    if is_ref(s):
        return {"ref": s}
    m = re.match(r"(id|text|label):(.*)", s, re.S)
    if m:
        return {"text" if m[1] == "label" else m[1]: m[2]}
    return {"any": s}


def show_target(target):
    if isinstance(target, str):
        return target
    return json.dumps(describe_element(target) if isinstance(target, Element) else target, ensure_ascii=False)


class Snapshot:
    def __init__(self, elements, app=None, keyboard=None, alert=None, screen=None):
        """keyboard: its frame, if it is up. alert: the elements of a system alert, if one is showing."""
        self.app = app
        self.keyboard = keyboard
        self.alert = alert or []
        self.all = _dedupe(elements + self.alert)
        screen = screen or (self.all[0].frame if self.all else None)
        keys = _keyboard_parts(self.all, keyboard)
        self.elements = [e for e in self.all if _interesting(e, screen) and id(e) not in keys]
        for number, element in enumerate(self.elements, 1):
            element.ref = f"e{number}"

    @classmethod
    def from_answer(cls, answer, app):
        """From the runner's answer to `dump`."""
        elements = parse_tree(answer.get("tree"), app)
        alert = parse_tree(answer.get("alert"), "com.apple.springboard")
        return cls(elements, app=app, keyboard=answer.get("keyboard"), alert=alert)

    def matches(self, target):
        """Elements matching a target. A plain string means: that identifier, else that exact label, value or
        placeholder, else the same ignoring case."""
        t = parse_target(target)
        if is_element(t):
            wanted = signature(t)
            return [e for e in self.elements if signature(e) == wanted]
        if t.get("ref"):
            return [e for e in self.elements if e.ref == t["ref"]]
        if "any" in t:
            wanted = t["any"]
            for test in (
                lambda e: e.id == wanted,
                lambda e: wanted in (e.label, e.value) or bool(e.placeholder) and wanted == e.placeholder,
                lambda e: any(v and v.lower() == wanted.lower() for v in (e.label, e.value, e.placeholder)),
            ):
                hits = [e for e in self.elements if test(e)]
                if hits:
                    return _outermost(hits)
            return []
        wanted_id, text = t.get("id"), t.get("text")
        if wanted_id is None and text is None:
            raise CtlError(f"Bad target: {show_target(target)}")
        return _outermost([
            e for e in self.elements
            if (wanted_id is None or e.id == wanted_id)
            and (text is None or text in (e.label, e.value) or bool(e.placeholder) and text == e.placeholder)
        ])  # fmt: skip

    def find(self, target):
        hits = self.matches(target)
        return hits[0] if hits else None

    def has(self, target):
        return bool(self.matches(target))

    def one(self, target):
        """Exactly one match, or an error saying why not."""
        hits = self.matches(target)
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise CtlError(f"Not on screen: {show_target(target)}")
        listed = [f"{e.ref} {e.type} {e.id or json.dumps(e.text, ensure_ascii=False)} at {e.center[0]},{e.center[1]}" for e in hits]
        raise CtlError(f"{len(hits)} elements match {show_target(target)}; use a ref from snapshot: {'; '.join(listed)}")

    def contains_text(self, text):
        """Whether any label, value or placeholder contains the string, ignoring case."""
        wanted = text.lower()
        return any(wanted in v.lower() for e in self.elements for v in (e.label, e.value, e.placeholder))

    def texts(self):
        """The visible texts, each once, in order."""
        seen = []
        for e in self.elements:
            for value in (e.label, e.value):
                if value and value not in seen:
                    seen.append(value)
        return seen

    def at(self, point):
        """Every element under a point."""
        x, y = point
        return [e for e in self.all if e.frame[0] <= x < e.frame[0] + e.frame[2] and e.frame[1] <= y < e.frame[1] + e.frame[3]]

    def under_keyboard(self, element):
        return bool(self.keyboard) and element.center[1] >= self.keyboard[1]


def _dedupe(elements):
    """A view that another process draws can come twice: in the app's snapshot and read by itself."""
    seen = set()
    out = []
    for e in elements:
        key = (e.type, e.id, e.label, e.value, tuple(e.frame), e.app)
        if key in seen and (e.id or e.label or e.value or e.type in CONTROLS):
            continue
        seen.add(key)
        out.append(e)
    return out


def _outermost(hits):
    """A button's label is often an element inside it too; the button is the one meant."""
    inside = {id(e) for e in hits for other in hits if other is not e and _contains(other, e)}
    return [e for e in hits if id(e) not in inside]


def _contains(outer, inner):
    p = inner.parent
    while p:
        if p is outer:
            return outer.label == inner.label or not inner.label
        p = p.parent
    return False


class Pixels:
    """The colors of a screenshot, looked up by points, as frames give them. `width` and `height` are in points;
    `scale` is pixels per point."""

    def __init__(self, data, width_px, height_px, row_bytes, depth, top_down, scale):
        self._data, self._row, self._depth, self._top_down = data, row_bytes, depth, top_down
        self.width_px, self.height_px, self.scale = width_px, height_px, scale
        self.width, self.height = width_px / scale, height_px / scale

    @classmethod
    def from_bmp(cls, data, screen_width):
        """From an uncompressed BMP of 24 or 32 bits a pixel, as `sips -s format bmp` writes, of a screen
        `screen_width` points wide."""
        if data[:2] != b"BM" or len(data) < 54:
            raise CtlError("Not a BMP")
        offset = int.from_bytes(data[10:14], "little")
        width = int.from_bytes(data[18:22], "little", signed=True)
        height = int.from_bytes(data[22:26], "little", signed=True)
        bits = int.from_bytes(data[28:30], "little")
        compression = int.from_bytes(data[30:34], "little")
        if bits not in (24, 32) or compression != 0 or width <= 0 or not height:
            raise CtlError(f"Unexpected BMP: {width}x{height}, {bits} bits, compression {compression}")
        depth = bits // 8
        row = (width * depth + 3) // 4 * 4
        return cls(memoryview(data)[offset:], width, abs(height), row, depth, height < 0, width / screen_width)

    def rgb(self, x, y):
        """The color at a point, as (red, green, blue). Points outside the screen are clamped to its edge."""
        px = min(max(int(x * self.scale), 0), self.width_px - 1)
        py = min(max(int(y * self.scale), 0), self.height_px - 1)
        if not self._top_down:
            py = self.height_px - 1 - py
        at = py * self._row + px * self._depth
        blue, green, red = self._data[at : at + 3]
        return red, green, blue

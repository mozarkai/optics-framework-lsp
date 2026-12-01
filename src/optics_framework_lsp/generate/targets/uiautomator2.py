# What each keyword becomes in a uiautomator2 script, and why the rest cannot.
#
# Every keyword in the catalog appears once, in EMIT or in UNSUPPORTED — a test asserts
# that, which is why this table lives beside `keywords.py` rather than in the framework:
# optics-framework's own `helper/generate.py` keeps two hand-copied keyword lists and both
# drifted to 32 of 51 without anything noticing.

from __future__ import annotations

import keyword
import re

NAME = "uiautomator2"
EXTENSION = ".py"
# Names the script already uses; `d` is every function's device.
RESERVED = {"main", "sys", "time", "u2", "d"} | set(keyword.kwlist)

from ..locators import REFUSED, kind
from ..refused import NO_NATIVE_FORM


def func_name(text: str) -> str:
    """A block name as a python identifier, lowercased and joined as the framework does."""
    cleaned = re.sub(r"[^0-9a-zA-Z]+", "_", text.strip().lower()).strip("_")
    return cleaned if cleaned and not cleaned[0].isdigit() else f"m_{cleaned}"


def literal(value: str) -> str:
    return repr(value)


def element_ref(name: str) -> str:
    return f"ELEMENTS[{name!r}]"


def var_ref(name: str) -> str:
    return f"VARS[{name!r}]"


def vet_locator(locator: str) -> str | None:
    """Why this locator has no form here, or None.

    Four of the framework's kinds have no native equivalent at all. `_find` splits a path
    from an accessibility id at run time, so nothing else needs deciding here -- except a
    path naming iOS types, which this device will never hold.
    """
    found = kind(locator)
    if found in REFUSED:
        return REFUSED[found]
    if found == "xpath" and "XCUIElementType" in locator:
        return "names XCUIElementType, which is an ios class and not an android one"
    return None


def _one(call: str):
    return lambda p: [call.format(*p)]


def _els(p: list[str]) -> str:
    """Assert keywords take one `|`-separated string of locators, not one locator — the
    same split `_assert_common` makes on the value."""
    return f"_split({p[0]})"


def _to(p: list[str], i: int, fallback: str = "30") -> str:
    return f"float({p[i]})" if len(p) > i and p[i] else fallback


def _or(p: list[str], i: int, fallback: str) -> str:
    return p[i] if len(p) > i and p[i] else fallback


def _rule(p: list[str], i: int) -> str:
    return _or(p, i, "'any'")


def _hard(p: list[str], check: str) -> str:
    """Reads `fail` the way optics' `_assert_common` does."""
    return f"{check} or str({p[4]}).strip().lower() == 'false'" if len(p) > 4 and p[4] else check


def _times(p: list[str], i: int, call: str) -> str:
    return f"for _ in range(int({p[i]})): {call}" if len(p) > i and p[i] else call


# keyword -> (how many params the translation reads, what it emits). Paired so a keyword
# cannot have an arity and no emitter, or the reverse.
EMIT: dict[str, tuple[int, object]] = {
    # lifecycle
    "launch app": (
        2, lambda p: [f"d.app_start({_or(p, 0, 'PACKAGE')}, {_or(p, 1, 'ACTIVITY')}, stop=True)"]
    ),
    "launch other app": (1, _one("d.app_start({0})")),
    "close and terminate app": (0, _one("d.app_stop(PACKAGE)")),
    "force terminate app": (1, _one("d.app_stop({0})")),
    "quit": (0, _one("d.app_stop(PACKAGE)")),
    "get app version": (1, _one('VARS["app_version"] = d.app_info({0})["versionName"]')),
    # pressing
    # Offsets apply only to OCR/image matches, which are refused here.
    "press element": (5, lambda p: [_times(p, 1, f"_at(d, {p[0]}, int({p[4]})).click()" if len(p) > 4 and p[4] else f"_find(d, {p[0]}).click()")]),
    "press element with index": (2, _one("_at(d, {0}, int({1})).click()")),
    "detect and press": (2, lambda p: [f"_press_if(d, {p[0]}, {_to(p, 1)})"]),
    # optics reads no repeat here.
    "press by coordinates": (3, _one("d.click(int({0}), int({1}))")),
    "press by percentage": (3, lambda p: [_times(p, 2, f"d.click(float({p[0]}) / 100, float({p[1]}) / 100)")]),
    "press checkbox": (1, _one("_find(d, {0}).click()")),
    "press radio button": (1, _one("_find(d, {0}).click()")),
    "go back": (0, _one('d.press("back")')),
    "press keycode": (1, _one("d.press(int({0}))")),
    # text
    "enter text": (2, _one("_find(d, {0}).set_text({1})")),
    "enter number": (2, _one("_find(d, {0}).set_text(str({1}))")),
    "enter text direct": (1, _one("d.send_keys({0})")),
    "enter text using keyboard": (1, _one("d.send_keys({0})")),
    # set_text("") is the clear that works on an xpath selector too; clear_text does not.
    "clear element text": (1, _one('_find(d, {0}).set_text("")')),
    "get text": (1, _one('VARS["last_text"] = _find(d, {0}).get_text()')),
    # assertions
    "assert presence": (
        5, lambda p: [f"assert {_hard(p, f'_wait(d, {_els(p)}, {_to(p, 1)}, {_rule(p, 2)})')}"]
    ),
    "assert visibility": (
        5, lambda p: [f"assert {_hard(p, f'_wait_visible(d, {_els(p)}, {_to(p, 1)}, {_rule(p, 2)})')}"]
    ),
    # Unlike validate screen, optics raises here, and its defaults are 10 and all.
    "validate element": (
        3, lambda p: [f"assert _wait(d, {_els(p)}, {_to(p, 1, '10')}, {_or(p, 2, repr('all'))})"]
    ),
    "validate screen": (3, lambda p: [f"_record(_wait(d, {_els(p)}, {_to(p, 1)}, {_rule(p, 2)}))"]),
    "is element": (3, lambda p: [f"assert _is(d, {p[0]}, {p[1]}, {_to(p, 2)})"]),
    "assert equality": (2, _one("assert {0} == {1}")),
    # movement
    "scroll": (1, _one("d.swipe_ext({0})")),
    "scroll from element": (3, _one("_swipe_from(d, {0}, {1}, int({2}))")),
    "scroll until element appears": (3, _one("_swipe_until(d, {0}, {1}, {2})")),
    "swipe until element appears": (3, _one("_swipe_until(d, {0}, {1}, {2})")),
    "swipe from element": (3, _one("_swipe_from(d, {0}, {1}, int({2}))")),
    "swipe": (4, _one("_swipe_at(d, int({0}), int({1}), {2}, int({3}))")),
    "swipe by percentage": (4, _one("_swipe_pct(d, float({0}), float({1}), {2}, int({3}))")),
    "swipe seekbar to right android": (1, _one("_seekbar_right(d, {0})")),
    "select dropdown option": (3, lambda p: [f"_select(d, {p[0]}, {p[1]}, {_to(p, 2)})"]),
    # everything else
    "sleep": (1, _one("time.sleep(float({0}))")),
    "capture screenshot": (0, _one("d.screenshot(_shot_path())")),
    "capture pagesource": (0, _one("_write_pagesource(d)")),
    # resolved at generation time — a module reference is a call to the function it made.
    "execute module": (1, _one("{0}(d)")),
}

# Why a keyword produces no code. These reach the caller's report verbatim, so each says
# what would have to change rather than only that it did not work.
UNSUPPORTED: dict[str, str] = {
    **NO_NATIVE_FORM,
    "condition": "branch targets are not in the parse payload; expose them and this emits an if",
    "run loop": "loop target and count are not in the parse payload",
    "date evaluate": "parameter semantics are not exposed by parse",
    "evaluate": "needs optics' own expression evaluator over the variable store",
    "execute script": "runs an arbitrary script; nothing to translate",
    "invoke api": "needs an http runtime and a variable store the generated script has not got",
    "read data": "needs optics' csv query grammar reimplemented",
    "get screen elements": "returns data a generated script has nowhere to put",
    "get interactive elements": "returns data a generated script has nowhere to put",
    "start appium session": "uiautomator2 has no driver session; connect is the whole setup",
    "initialise setup": "the generated harness already does this",
    "get driver session id": "uiautomator2 has no session id",
}


# The helpers the emitted calls stand on, inlined so one generated file is the whole
# deliverable. `_wait` polls every 200ms; optics' own locate retries on a ~1.8s interval,
# which is where most of the wall-clock difference between the two lives.
def _setting(value: str) -> str:
    # App Studio exports `ENV:NAME` for values the device farm supplies at run time.
    return f"os.environ[{value[4:]!r}]" if value.startswith("ENV:") else repr(value)


_PRELUDE = '''\
import os
import sys
import time
from pathlib import Path

import uiautomator2 as u2

SERIAL = {serial}
PACKAGE = {package}
ACTIVITY = {activity}

VARS = {{}}
SOFT = []

OUT = Path(__file__).parent / "output"


def _selector(d, locator):
    """A locator is an xpath when it reads like one, else an accessibility id — the same
    split `determine_element_type` makes, so a name resolves here as it does under optics."""
    if locator.startswith(("//", "(")):
        return d.xpath(locator)
    return d(description=locator)


def _locators(value):
    """An element is a list of fallbacks; a variable or a literal is one locator."""
    return [value] if isinstance(value, str) else value


def _now(d, value):
    """The first locator that matches right now, in the suite's order, or None."""
    for locator in _locators(value):
        selector = _selector(d, locator)
        if selector.exists:
            return selector
    return None


def _find(d, value):
    """Every locator is polled together inside uiautomator2's own wait, so a fallback costs
    no extra time on a miss."""
    locators = _locators(value)
    deadline = time.time() + d.settings["wait_timeout"]
    while True:
        selector = _now(d, locators)
        if selector is not None:
            return selector
        if time.time() >= deadline:
            raise AssertionError("none of %r matched" % (locators,))
        time.sleep(0.2)


def _at(d, value, index):
    *rest, last = _locators(value)
    pick = lambda l: d.xpath(l).all() if l.startswith(("//", "(")) else d(description=l)
    for locator in rest:
        if len(pick(locator)) > index:
            return pick(locator)[index]
    return pick(last)[index]


def _locator_end(text, start):
    """Where the locator at `start` ends. An xpath or `css=` one runs past a `|` inside quotes,
    brackets or parentheses, as `split_locators` reads it; plain text ends at the next `|`."""
    head = text[start:].lstrip().lower()
    if not head.startswith(("/", "(", "xpath=", "css=")):
        end = text.find("|", start)
        return len(text) if end < 0 else end
    escapes = not head.startswith(("/", "(", "xpath="))
    depth, quote, i = 0, "", start
    while i < len(text):
        char = text[i]
        if escapes and char == "\\\\":
            i += 2
            continue
        if char == "|" and depth == 0 and not quote:
            return i
        if quote:
            quote = "" if char == quote else quote
        elif char in "\\"'":
            quote = char
        elif char in "[(":
            depth += 1
        elif char in "])":
            depth = max(depth - 1, 0)
        i += 1
    return len(text)


def _split(value):
    """Assert keywords take one `|`-separated string of locators, as `_assert_common` splits
    it. An element is already its own list of fallbacks, and counts as one entry."""
    if not isinstance(value, str):
        return [value]
    parts, start = [], 0
    while True:
        end = _locator_end(value, start)
        parts.append(value[start:end].strip())
        if end >= len(value):
            return [part for part in parts if part]
        start = end + 1


def _wait(d, values, timeout, rule="any"):
    deadline = time.time() + timeout
    while True:
        hits = [_now(d, value) is not None for value in values]
        if any(hits) if rule.lower() == "any" else all(hits):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def _wait_visible(d, values, timeout, rule="any"):
    """Present is in the tree; visible is on screen, which uiautomator2 reports as a
    visibleBounds with area."""
    deadline = time.time() + timeout
    while True:
        hits = []
        for value in values:
            element = _now(d, value)
            box = element.info.get("visibleBounds") if element is not None else None
            hits.append(bool(box) and box["right"] > box["left"] and box["bottom"] > box["top"])
        if any(hits) if rule.lower() == "any" else all(hits):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def _press_if(d, value, timeout):
    """Tolerant press: a miss is not a failure, as `detect_and_press` treats it."""
    if _wait(d, [value], float(timeout)):
        _now(d, value).click()


def _record(ok):
    """A soft check: recorded, never raised, the way validate_* behaves."""
    SOFT.append(bool(ok))


_FLAGS = {{"enabled": ("enabled", True), "disabled": ("enabled", False),
          "checked": ("checked", True), "unchecked": ("checked", False)}}


def _is(d, value, state, timeout):
    """Is Element: visible waits for the element and invisible for it to go; the rest are one look."""
    state = str(state).strip().lower()
    if state == "visible":
        return _wait(d, [value], float(timeout))
    if state == "invisible":
        deadline = time.time() + float(timeout)
        while _now(d, value) is not None:
            if time.time() >= deadline:
                return False
            time.sleep(0.2)
        return True
    if state not in _FLAGS:
        raise ValueError("unknown element state: " + state)
    key, wanted = _FLAGS[state]
    element = _now(d, value)
    return element is not None and bool(element.info[key]) == wanted


def _bounds(d, locator):
    return _find(d, locator).info["bounds"]


_DIRECTIONS = {{"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}}


def _swipe_from(d, locator, direction, length):
    """From the element's top or left edge, as optics' `swipe_element` starts."""
    box = _bounds(d, locator)
    dx, dy = _DIRECTIONS[direction.lower()]
    x = (box["left"] + box["right"]) // 2 if dx == 0 else box["left"]
    y = (box["top"] + box["bottom"]) // 2 if dy == 0 else box["top"]
    d.swipe(x, y, x + dx * length, y + dy * length)


def _swipe_at(d, x, y, direction, length):
    dx, dy = _DIRECTIONS[direction.lower()]
    d.swipe(x, y, x + dx * length, y + dy * length)


def _swipe_pct(d, px, py, direction, length):
    width, height = d.window_size()
    _swipe_at(d, int(width * px / 100), int(height * py / 100), direction, length)


def _swipe_until(d, value, direction, timeout):
    deadline = time.time() + float(timeout)
    while _now(d, value) is None:
        if time.time() >= deadline:
            raise AssertionError("never appeared: %r" % (value,))
        d.swipe_ext(direction.lower())


def _seekbar_right(d, locator):
    box = _bounds(d, locator)
    cy = (box["top"] + box["bottom"]) // 2
    d.drag(box["left"], cy, box["right"], cy)


def _select(d, locator, option, timeout):
    _find(d, locator).click()
    deadline = time.time() + float(timeout)
    while not d(text=option).exists:
        # Assumes the open list is the last scrollable; optics diffs the screen.
        lists = d.xpath('//*[@scrollable="true"]').all()
        if time.time() >= deadline or not lists:
            raise AssertionError("%r never appeared in the dropdown" % (option,))
        lists[-1].swipe("up")
    d(text=option).click()


def _shot_path():
    OUT.mkdir(parents=True, exist_ok=True)
    return str(OUT / ("screenshot-%d.png" % int(time.time() * 1000)))


def _write_pagesource(d):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / ("pagesource-%d.xml" % int(time.time() * 1000))
    path.write_text(d.dump_hierarchy(), encoding="utf-8")
'''

_MAIN = '''\

def main():
    d = u2.connect(SERIAL)
    failed = 0
    for name, case in sorted(globals().items()):
        if not name.startswith("test_") or not callable(case):
            continue
        try:
            case(d)
        except Exception as error:
            failed += 1
            print("FAIL %s: %s" % (name, error))
        else:
            print("PASS %s" % name)
    if SOFT and not all(SOFT):
        print("soft checks: %d of %d passed" % (sum(SOFT), len(SOFT)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
'''


def render(config: dict, elements: dict[str, list[str]], modules: list, cases: list) -> str:
    """One module-level function per module, one per test case, and a runner."""
    out = [
        "# Generated by `optics-lsp generate`. Do not edit — regenerate instead.",
        "#",
        "# This talks to the device directly. An element's locators are tried in order, but",
        "# what optics does once they all miss (ocr, image templates, self-heal) is not here:",
        "# the step fails.",
        "",
        _PRELUDE.format(
            serial=_setting(config.get("serial", "")),
            package=_setting(config.get("package", "")),
            activity=_setting(config.get("activity", "")),
        ),
        "",
        "ELEMENTS = {",
        *[f"    {name!r}: {locators!r}," for name, locators in elements.items()],
        "}",
        "",
        "",
        "# Modules",
        "",
    ]
    for name, ident, body in modules:
        out += [f"def {ident}(d):", f"    {name!r}"]
        out += [f"    {line}" for line in body] or ["    pass"]
        out += [""]
    out += ["# Test cases", ""]
    for name, ident, body in cases:
        out += [f"def test_{ident}(d):", f"    {name!r}"]
        out += [f"    {line}" for line in body] or ["    pass"]
        out += [""]
    return "\n".join(out) + _MAIN

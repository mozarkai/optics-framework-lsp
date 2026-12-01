# The framework's keyword signatures, from the generated table in `keywords.py`.
#
# Hardcoded rather than read from the user's install: importing `optics_framework.api.*`
# pulls numpy, cv2, pandas and skimage, so probing needs a ~342 MB install and fails outright
# when one of those is broken — leaving a project with no keyword diagnostics at all. Run
# `scripts/update_catalog.py` to refresh the table against a new optics release.

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from .keywords import FACADE_ONLY, KEYWORDS, OPTICS_VERSION


@dataclass(slots=True)
class Keyword:
    required: int
    variadic: bool
    # Positional names in order. Python forbids a defaulted param before a plain one, so
    # the first `required` of these are the mandatory ones.
    params: list[str]
    # The framework's own docstring, which is where the accepted values are written.
    doc: str = ""
    # What an omitted param falls back to, already repr'd, by param name.
    defaults: dict[str, str] = field(default_factory=dict)
    returns: bool = True


Catalog = dict[str, Keyword]


def slug(name: str | None) -> str:
    """A step name as `_execute_single_keyword` resolves it. Whitespace and underscores
    both collapse: `keyword_map` is keyed by the Python method names, so `press_element`
    and `Press Element` are one keyword. Module names it looks up raw."""
    return " ".join((name or "").replace("_", " ").split()).lower()


# Copied out of the table so a caller mutating a Keyword cannot corrupt it.
CATALOG: Catalog = {
    name: Keyword(
        required=signature["required"],
        variadic=signature["variadic"],
        params=list(signature["params"]),
        doc=signature["doc"],
        defaults=dict(signature["defaults"]),
        returns=signature["returns"],
    )
    for name, signature in KEYWORDS.items()
}


# -1 already means "no param" in completion.
STORE_AS = -2


def stored_name(param: str) -> str | None:
    """The engine drops a store_as cell before binding the rest."""
    key, sep, value = param.partition("=")
    return value.strip() if sep and key.strip() == "store_as" else None


def free_count(params: Sequence[str]) -> int:
    """How many params a step gives the keyword: a store_as cell is dropped before binding."""
    return sum(stored_name(p) is None for p in params)


_KEYWORD_PARAM = re.compile(r"(?<![=!<>])=(?!=)")
_LOCATOR_PREFIXES = {"text", "css", "xpath"}


def is_keyword_param(param: str) -> bool:
    """A `key=value` cell, which is not an xpath or a comparison that happens to hold a `=`."""
    return not param.startswith(("/", "(")) and _KEYWORD_PARAM.search(param) is not None


def named_at(names: Sequence[str], params: Sequence[str]) -> dict[int, str]:
    """Which written params bind by name, as `named_params` decides it: a `key=` names a slot
    only when the keyword has a param of that name, so a locator like `text=Login` stays a
    value. And a first param `text=`, `css=` or `xpath=` is the element of a keyword that
    starts with `element`, unless `element=` is written."""
    written = {p.split("=", 1)[0].strip() for p in params if is_keyword_param(p)}
    locator_first = list(names[:1]) == ["element"] and "element" not in written
    named: dict[int, str] = {}
    for i, param in enumerate(params):
        if not is_keyword_param(param):
            continue
        key = param.split("=", 1)[0].strip()
        if key in names and not (i == 0 and locator_first and key in _LOCATOR_PREFIXES):
            named[i] = key
    return named


def slots(
    step_name: str | None, params: Sequence[str], catalog: Catalog | None = None
) -> list[tuple[int, str]]:
    """Each param as the slot it binds and the value alone.

    `split_params_by_signature`'s rule: a `name=` binds that slot wherever it is written,
    the rest bind by position. Against the shipped signature by default.
    """
    found = (catalog if catalog is not None else CATALOG).get(slug(step_name))
    names = found.params if found else []
    named = named_at(names, params)

    bound: list[tuple[int, str]] = []
    free = 0
    for i, param in enumerate(params):
        if (name := stored_name(param)) is not None:
            bound.append((STORE_AS, name))
        elif i in named:
            bound.append((names.index(named[i]), param.partition("=")[2].strip()))
        else:
            bound.append((free, param))
            free += 1
    return bound

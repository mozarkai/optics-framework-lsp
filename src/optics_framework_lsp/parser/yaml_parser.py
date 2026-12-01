# File kind comes from top-level keys, not filename
#
# Mirrors `optics_framework/common/runner/data_reader.py`'s `YAMLDataReader`, which is
# what `optics execute` and `optics dry_run` use. `optics generate` ships a second,
# more permissive yaml reader of its own; it is deliberately not followed here, because
# the runner is what decides whether a suite actually runs.
#
# `yaml.compose` rather than `yaml.safe_load`: a composed node carries `start_mark` and
# `end_mark`, and without them every row number and every rename span would be a guess.

from __future__ import annotations

import re
from collections.abc import Iterable

import yaml

from ..keyword_catalog import CATALOG, slug
from .ast import AST, Block, Element, IssueKind, Locator, SourceIssue, Span, Step, merge_api_collection

# The keys the reader looks up, spelt exactly as it spells them. Public: `validation`
# needs them to say which key a misspelt one should have been. `read_test_cases` does
# `data.get("Test Cases")`, so nothing else loads — however the file was classified.
SECTIONS = {"test_cases": "Test Cases", "modules": "Modules", "elements": "Elements"}

_STR = "tag:yaml.org,2002:str"
_NULL = "tag:yaml.org,2002:null"
_MERGE = "tag:yaml.org,2002:merge"

# What a normalised top-level key classifies the file as, as `_identify_yaml_content`
# matches them. Deliberately looser than `SECTIONS`: that gap is a diagnostic.
CLASSIFY = {
    "test cases": "test_cases",
    "test_cases": "test_cases",
    "test-cases": "test_cases",
    "testcases": "test_cases",
    "modules": "modules",
    "elements": "elements",
    "api": "api",
    "apis": "api",
}

# Error definitions have no yaml reader at all: `_load_error_definitions` hardcodes the
# csv one. Recognised only so we can say so.
_ERRORS = {"error definitions", "error_definitions", "error-definitions"}


def _issue(
    issues: list[SourceIssue],
    uri: str,
    node: yaml.Node,
    kind: IssueKind,
    detail: str = "",
) -> None:
    """One misshapen thing, against the line it starts on."""
    issues.append(SourceIssue(uri=uri, row=_row(node), kind=kind, detail=detail))


def _row(node: yaml.Node) -> int:
    """The 1-based line a node starts on, as the rest of the ast counts rows."""
    return node.start_mark.line + 1


def _span(node: yaml.Node) -> Span | None:
    """Where a scalar sits on its line. Nothing for a scalar spanning several lines: a
    folded or block scalar has no contiguous run of source matching its value, so an
    edit cannot be placed inside it."""
    if node.start_mark.line != node.end_mark.line:
        return None
    return node.start_mark.column, node.end_mark.column


def _pairs(node: yaml.Node) -> list[tuple[yaml.ScalarNode, yaml.Node]]:
    """A mapping's entries as `safe_load` builds its dict: a `<<` merge brings in the entries of
    the mapping, or of the list of mappings with the earlier one winning, that it names; a key
    written beside it overrides the merged one; a key written twice keeps its last. One whose
    key is not a plain scalar is dropped, since the reader could not look it up by name."""
    if not isinstance(node, yaml.MappingNode):
        return []
    merged: dict[str, tuple[yaml.ScalarNode, yaml.Node]] = {}
    own: dict[str, tuple[yaml.ScalarNode, yaml.Node]] = {}
    for key, value in node.value:
        if key.tag == _MERGE:
            for source in value.value if isinstance(value, yaml.SequenceNode) else [value]:
                for k, v in _pairs(source):
                    merged.setdefault(_text(k), (k, v))
        elif isinstance(key, yaml.ScalarNode):
            own[_text(key)] = (key, value)
    return list({**merged, **own}.values())


def _text(node: yaml.Node) -> str:
    """A scalar as the reader sees it, which is always `str(value).strip()`."""
    return str(node.value).strip()


def _origin(node: yaml.ScalarNode) -> int | None:
    """The column the scalar's own text starts at, when the source is a faithful run of
    its value. Nothing when it is not — a block scalar spans lines and an escaped one is
    shorter in source than in value, so no offset inside it can be trusted."""
    span = _span(node)
    if span is None:
        return None

    quote = 1 if node.style in ("'", '"') else 0
    start, end = span[0] + quote, span[1] - quote
    return start if end - start == len(str(node.value)) else None


def _inner(node: yaml.ScalarNode):
    """A mapping from an index into the stripped text to a span in the source, or
    nothing when the scalar cannot be indexed into."""
    origin = _origin(node)
    raw = str(node.value)
    lead = len(raw) - len(raw.lstrip())

    def at(start: int, end: int) -> Span | None:
        if origin is None:
            return None
        return origin + lead + start, origin + lead + end

    return raw.strip(), at


def _no_span(start: int, end: int) -> Span | None:
    return None


def _step_text(node: yaml.Node):
    """A step as `yaml_steps` reads it, `str(step).strip()`: nothing for a null or blank one,
    and no spans for one that is not written as a string, since its text is not its source."""
    if isinstance(node, yaml.ScalarNode) and node.tag == _STR:
        text, at = _inner(node)
        return (text, at) if text else None
    if isinstance(node, yaml.ScalarNode) and node.tag == _NULL:
        return None
    text = str(_CONSTRUCTOR.construct_object(node, deep=True)).strip()
    return (text, _no_span) if text else None


def _test_step(node: yaml.Node, uri: str) -> Step | None:
    """A test step names a module, and nothing more: `read_test_cases` only strips it."""
    if (found := _step_text(node)) is None:
        return None

    text, at = found
    return Step(step_name=text, row=_row(node), name_span=at(0, len(text)))


# A quoted run holds together, so a value written entirely in quotes can carry a space. The
# quotes inside a locator (`//button[@id="save"]`) are not at the start of the value, so they
# stay; `_unwrap` gives up only the ones wrapping a value whole.
_TOKEN = re.compile(r"""(?:[^\s"']|"[^"]*"|'[^']*')+""")
_WRAPPED = re.compile(r"""^(?P<q>["'])(?P<body>.*)(?P=q)$""", re.S)


def _unbalanced(text: str) -> bool:
    """Whether the token pattern would skip a non-whitespace character, which only an
    unpaired quote makes it do. Counting each quote character instead reads the apostrophe
    in `text="Bob's file"` as an unpaired one and splits a value the reader keeps whole."""
    gap = 0
    for match in _TOKEN.finditer(text):
        if text[gap : match.start()].strip():
            return True
        gap = match.end()
    return bool(text[gap:].strip())


def tokens(text: str) -> list[re.Match]:
    """A step's whitespace-separated tokens, as the reader splits them — quoted runs whole. An
    unbalanced quote falls back to plain whitespace, which is what the reader does too."""
    if _unbalanced(text):
        return list(re.finditer(r"\S+", text))
    return list(_TOKEN.finditer(text))


def unwrap(token: str) -> str:
    """The value the runner sees: a token, or a `name=` value, written entirely in quotes
    without them. A whole token is tried first, so `"text=Sign In"` is one quoted value."""
    if whole := _WRAPPED.match(token):
        return whole["body"]
    key, sep, value = token.partition("=")
    if sep and (found := _WRAPPED.match(value)):
        return f"{key}={found['body']}"
    return token


# A word that could be part of a keyword's name: letters, and nothing else. A param that
# is a number, a `${...}`, a `name=value`, a quoted value or a locator is none of these.
_NAME_WORD = re.compile(r"^[A-Za-z][A-Za-z_]*$")


def _mistyped(name: str, params: list[str]) -> bool:
    """Whether a catalog match is really the front half of a misspelt longer keyword, as
    `_mistyped` decides it in `data_reader`.

    `Swipe By Percent ${x} ${y}` matches `swipe`, leaving `By` and `Percent` as params —
    which the runner would dispatch, quietly doing the wrong thing instead of reporting an
    unknown keyword. Two exact signals, and both need the next param to be a bare word:
    the word continues a name the catalog knows (`swipe by` -> `swipe by percentage`), or
    the match cannot hold this many params (`scroll` takes two, and this leaves it three).
    """
    if not params or not _NAME_WORD.match(params[0]):
        return False

    extended = slug(f"{name} {params[0]}") + " "
    if any(known.startswith(extended) for known in CATALOG):
        return True

    found = CATALOG.get(slug(name))
    return found is not None and not found.variadic and len(params) > len(found.params)


def _split(
    text: str, words: list[re.Match], modules: frozenset[str]
) -> tuple[int, int] | None:
    """Where the keyword name ends, as `_parse_module_step` decides it: the longest run of
    leading words the catalog names, else the first `${...}`. Returned as (end of the
    keyword, start of the params) — the two differ when a `${...}` is preceded by spaces.

    A name the project defines as a module is that module and nothing is split off it, or
    a module called `Sleep Well` would be read as `Sleep` with a param. Matched on the
    slug, which is how the reader matches it: `sleep well` names `Sleep Well` too.

    The catalog answers next because a keyword whose first param is a plain value has no
    `${...}` to split on; `Sleep 5` used to be read as one keyword named `sleep 5`. A match
    that is really a misspelt longer name is passed over, so the step reports the name it
    was written with.
    """
    if slug(text) in modules:
        return None

    for count in range(len(words), 0, -1):
        name = text[words[0].start() : words[count - 1].end()]
        if CATALOG.get(slug(name)) is None:
            continue
        rest = [unwrap(word.group()) for word in words[count:]]
        if _mistyped(name, rest):
            break
        after = words[count].start() if count < len(words) else len(text)
        return words[count - 1].end(), after

    # The name ends at the token holding the first `${...}`, not at the `${` itself, or
    # `timeout=${t}` is cut in half and `timeout=` read as part of the keyword's name.
    for word in words:
        if "${" in word.group():
            return word.start(), word.start()
    return None


def _module_step(
    node: yaml.Node,
    uri: str,
    modules: frozenset[str] = frozenset(),
) -> Step | None:
    """A module step, split as `_parse_module_step` splits it: a keyword name and its
    whitespace-separated params."""
    if (found := _step_text(node)) is None:
        return None

    row = _row(node)
    text, at = found

    words = tokens(text)
    split = _split(text, words, modules)
    if split is None:
        # Neither the catalog nor a `${...}` claims any of it, so the reader takes the
        # whole string as the keyword — which is how a step naming another module
        # reaches the runner. `_unknown_steps` says so when nothing answers to it.
        return Step(step_name=text, row=row, name_span=at(0, len(text)))

    end, start = split
    keyword = text[:end].strip()
    if not keyword:
        # `_process_module_steps` drops a step whose keyword came out empty.
        return None

    # The span covers the quotes, the param does not: an editor should select what was
    # written, while the step carries what the runner will be given.
    params = tokens(text[start:])
    return Step(
        step_name=keyword,
        row=row,
        params=[unwrap(m.group()) for m in params],
        name_span=at(0, len(keyword)),
        # All or nothing: `at` answers for every index or for none, so this drops
        # every param's span together rather than misaligning them with `params`.
        param_spans=[
            span
            for m in params
            if (span := at(start + m.start(), start + m.end())) is not None
        ],
        raw=text,
    )


# Every other section needs the line numbers composing keeps; an api definition needs the
# values. Reads a composed node as `safe_load` would, so `expected_status: 200` stays an int.
_CONSTRUCTOR = yaml.constructor.SafeConstructor()


def _api_collections(node: yaml.Node, into: dict[str, dict]) -> None:
    """Every collection an `api` section defines, merged into `into` by name."""
    data = _CONSTRUCTOR.construct_object(node, deep=True)
    if not isinstance(data, dict):
        return
    for name, collection in (data.get("collections") or {}).items():
        if isinstance(collection, dict):
            merge_api_collection(into, str(name), collection)


def _api_elements(node: yaml.Node, uri: str) -> Iterable[Element]:
    """Every name an api's `extract` binds. `_extract_values_from_response` adds each key to
    the store `read_elements` fills, so `${name}` reads one like any other — the value just
    comes from the response rather than a cell, which is why there is no locator."""
    for key, value in _pairs(node):
        if _text(key) != "extract":
            yield from _api_elements(value, uri)
        else:
            for name, _ in _pairs(value):
                if text := _text(name):
                    yield Element(text, [], uri, _row(name), _span(name))


def _entries(node: yaml.Node) -> list[tuple[yaml.ScalarNode, yaml.Node]]:
    """The (name, steps) pairs of a `Test Cases` or `Modules` section, as `named_entries`
    reads it: one mapping, or a list of mappings with anything else in the list skipped."""
    if isinstance(node, yaml.MappingNode):
        items = [node]
    elif isinstance(node, yaml.SequenceNode):
        items = node.value
    else:
        return []
    return [pair for item in items for pair in _pairs(item)]


def _step_nodes(steps: yaml.Node) -> list[yaml.Node]:
    """A block's steps, as `yaml_steps` reads them: a list, or one string standing for one step."""
    if isinstance(steps, yaml.SequenceNode):
        return steps.value
    if isinstance(steps, yaml.ScalarNode) and steps.tag == _STR:
        return [steps]
    return []


def _blocks(node: yaml.Node, uri: str, step):
    """A `Test Cases` or `Modules` section: each entry names a block and lists its steps."""
    blocks: dict[str, Block] = {}
    for key, steps in _entries(node):
        name = _text(key)
        nodes = _step_nodes(steps)
        # `if name and steps` is decided on the written steps, before any is parsed, so a
        # block whose only step parses to nothing still exists.
        if not name or not any(_step_text(value) for value in nodes):
            continue
        found = [s for value in nodes if (s := step(value, uri))]

        # `test_cases[name] = steps`: a name written twice keeps the last, unlike a csv's rows.
        blocks[name] = Block(name=name, uri=uri, start_row=_row(key), name_span=_span(key), steps=found)

    return list(blocks.values())


def _elements(node: yaml.Node, uri: str, issues: list[SourceIssue]) -> list[Element]:
    """An `Elements` section: a mapping of name to one locator or to a list of them,
    which `resolve_with_fallback` tries in order."""
    if not isinstance(node, yaml.MappingNode):
        _issue(issues, uri, node, "yaml-section-shape", "Elements")
        return []

    found: list[Element] = []
    for key, value in _pairs(node):
        name = _text(key)
        if not name:
            continue

        values = value.value if isinstance(value, yaml.SequenceNode) else [value]
        locators = [
            Locator(_text(v), *(_span(v) or (0, 0)), row=_row(v))
            for v in values
            if isinstance(v, yaml.ScalarNode) and _text(v)
        ]
        # `if name and values` — a name with nothing under it is dropped.
        if locators:
            found.append(
                Element(
                    name=name,
                    locators=locators,
                    uri=uri,
                    row=_row(key),
                    name_span=_span(key),
                )
            )

    return found


def _config(keys: set[str]) -> bool:
    """As `_is_config_file` decides it, on the keys as written rather than normalised.
    Not by filename: the runner never looks at one."""
    return "driver_sources" in keys and bool(
        keys & {"element_sources", "elements_sources"}
    )


def _problem(error: yaml.YAMLError) -> tuple[int, str]:
    """Where the parser gave up, and what it said. A `MarkedYAMLError` knows the line;
    anything else is reported against the first."""
    mark = getattr(error, "problem_mark", None)
    problem = getattr(error, "problem", None) or str(error).splitlines()[0]
    return (mark.line + 1 if mark else 1), problem


def _compose(ast: AST, uri: str, content: str) -> yaml.Node | None:
    try:
        return yaml.compose(content)
    except yaml.YAMLError as error:
        # `read_file` logs this and returns `{}`, so every section loads empty and the
        # run fails later on something unrelated — usually "no test cases to run".
        row, problem = _problem(error)
        ast.issues.append(
            SourceIssue(uri=uri, row=row, kind="yaml-parse-error", detail=problem)
        )
        return None


def _module_names(root: yaml.Node | None) -> Iterable[str]:
    """Every module a file defines, from the keys alone. `_load_modules` gathers these
    across the project before a single step is parsed, so a step naming one is read as
    that module rather than as the keyword its leading words happen to spell."""
    if root is None:
        return
    for key, value in _pairs(root):
        # `read_module_names` does `data.get("Modules")`, so a mis-cased key holds no
        # names — the same gap that makes its section read as nothing.
        if _text(key) != SECTIONS["modules"]:
            continue
        for name, _ in _entries(value):
            if text := _text(name):
                yield text


def _parse(ast: AST, uri: str, root: yaml.Node, modules: frozenset[str]) -> None:
    if not isinstance(root, yaml.MappingNode):
        return

    pairs = _pairs(root)
    kinds: list[str] = []

    for key, value in pairs:
        name = _text(key)
        normalised = name.lower()

        if normalised in _ERRORS:
            # There is no yaml reader for these at all: `_load_error_definitions`
            # hardcodes the csv one, so the section is never even looked at.
            _issue(ast.issues, uri, key, "yaml-error-definitions-unread", name)
            continue

        kind = CLASSIFY.get(normalised)
        if kind is None:
            continue
        if kind not in kinds:
            kinds.append(kind)

        # Classification normalises case; the reader does not. A key that classifies
        # but is not spelt exactly is found by discovery and then read as nothing.
        if kind in SECTIONS and name != SECTIONS[kind]:
            _issue(ast.issues, uri, key, "yaml-section-key-case", name)
            continue

        if kind == "test_cases":
            ast.test_cases += _blocks(value, uri, _test_step)
        elif kind == "modules":
            ast.modules += _blocks(value, uri, lambda node, at: _module_step(node, at, modules))
        elif kind == "elements":
            ast.elements += _elements(value, uri, ast.issues)
        elif kind == "api":
            ast.elements += _api_elements(value, uri)
            _api_collections(value, ast.api_collections)

    if _config({_text(key) for key, _ in pairs}):
        kinds.append("config")

    if kinds:
        ast.kinds[uri] = ",".join(kinds)


def parse_yaml_sources(files: Iterable[tuple[str, str]]) -> AST:
    ast = AST()
    # Composed first and read second, because a step splits against the module names of
    # every file, not just its own — and composing twice would double the parse errors.
    composed = [(uri, _compose(ast, uri, content)) for uri, content in files]
    modules = frozenset(
        slug(name) for _, root in composed for name in _module_names(root)
    )
    for uri, root in composed:
        if root is not None:
            _parse(ast, uri, root, modules)
    return ast

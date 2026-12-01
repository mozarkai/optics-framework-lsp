# Rules turn an AST into findings, keyed by uri.
#
# Deliberately protocol-free: a `Finding` is a plain dataclass, not an
# `lsprotocol.Diagnostic`. Importing `lsprotocol.types` costs ~290ms, which a long-lived
# server pays once but a per-call CLI would pay every time. Each transport converts.

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from functools import partial
from operator import attrgetter

from .keyword_catalog import FACADE_ONLY, STORE_AS, Catalog, Keyword, free_count, named_at, slots, slug, stored_name
from .parser.ast import AST, Block, ErrorDefinition, IssueKind, Step
from .parser.yaml_parser import CLASSIFY, SECTIONS

SOURCE = "optics"

# The two `DiagnosticSeverity` values we ever emit. Ints, and `DiagnosticSeverity` is an
# int-based enum, so a transport can hand these straight to lsprotocol.
ERROR = 1
WARNING = 2


@dataclass(slots=True)
class Finding:
    """One problem with one row. `row` is 1-based, as the framework counts rows."""

    severity: int
    code: str
    message: str
    row: int

    @property
    def line(self) -> int:
        """The 0-based line a client wants. The only definition of this conversion."""
        return max(self.row - 1, 0)


# `whole_var_name` and `substitute_vars` strip the name, so `${ a }` is `a`; the group excludes the padding.
VAR = re.compile(r"\$\{\s*([^}\s](?:[^}]*[^}\s])?)\s*\}")
# $${name} is optics' escape for a literal ${name}, not a reference.
EMBEDDED_VAR = re.compile(r"(?<!\$)" + VAR.pattern)

# Keywords that bind a name instead of reading one, and which params hold the names.
# Taken from the optics-framework source: most store under the name in their first
# param, while Run Loop takes variable/iterable pairs after its target module.
_DECLARES = {
    "read data": slice(0, 1),
    "evaluate": slice(0, 1),
    "date evaluate": slice(0, 1),
    "run loop": slice(1, None, 2),
}


def _bare(name: str) -> str:
    """Declarations are written either plainly or as ${name}."""
    return name.strip().removeprefix("${").removesuffix("}").strip()


# Severity and message for each way a file is misshapen. The key is the diagnostic code
# as well, so a caller matching on `yaml-section-shape` sees the name used here.
#
# Every yaml kind is an error, and for the same reason each time — the reader logs the
# problem and carries on with an empty section, so the run fails later somewhere that
# says nothing about the real cause.
_ISSUES: dict[IssueKind, tuple[int, str]] = {
    "popup-rules-invalid": (
        ERROR,
        "{detail}, and optics stops the run with E0501",
    ),
    "csv-blank-param-cell": (
        WARNING,
        "A blank param cell is skipped, so the params after it move up one place. Write the "
        "default value instead of leaving it blank",
    ),
    "csv-misnamed-elements-header": (
        ERROR,
        "Element_Name with no Element_ID column, so no element has a locator, and optics "
        "stops the run with E0503. Write the header Element_Name,Element_ID",
    ),
    "yaml-parse-error": (
        ERROR,
        "Malformed yaml ({detail}), which optics reads as an empty file rather than "
        "reporting",
    ),
    "yaml-section-key-case": (
        ERROR,
        "`{detail}` is found but never read: the reader looks up `{exact}` with the "
        "case intact, so this section loads as empty",
    ),
    "yaml-section-shape": (
        ERROR,
        "`{detail}` must be a mapping of names to locators; anything else aborts the "
        "whole run",
    ),
    "yaml-error-definitions-unread": (
        WARNING,
        "`{detail}` is never read: error definitions have no yaml form, only csv",
    ),
}

_Keyed = tuple[str, Finding]


def _diag(uri: str, row: int, severity: int, code: str, message: str) -> _Keyed:
    return uri, Finding(severity=severity, code=code, message=message, row=row)


def _hygiene(ast: AST) -> Iterator[_Keyed]:
    for issue in ast.issues:
        severity, template = _ISSUES[issue.kind]
        exact = SECTIONS.get(CLASSIFY.get(issue.detail.strip().lower(), ""), "")
        yield _diag(
            issue.uri,
            issue.row,
            severity,
            issue.kind,
            template.format(detail=issue.detail, exact=exact),
        )


def _duplicates(ast: AST) -> Iterator[_Keyed]:
    # A second module or test case of the same name overwrites the first, wherever the
    # files sit: `add_module_definition` assigns and `merge_dicts` keeps the later one.
    # Elements instead merge into one list, which is how platform variants coexist, so
    # for those only a single file repeating a row is a problem.
    seen: dict[tuple[str, str, str], list[tuple[str, int, tuple | None]]] = defaultdict(list)
    for kind, name, uri, row, value in (
        [("test case", b.name, b.uri, b.start_row, None) for b in ast.test_cases]
        + [("module", b.name, b.uri, b.start_row, None) for b in ast.modules]
        + [
            ("element", e.name, e.uri, e.row, tuple(l.text for l in e.locators))
            for e in ast.elements
            # An api rebinding a name replaces it rather than repeating it, and only an
            # api-bound element carries no locator.
            if e.locators
        ]
    ):
        seen[(kind, name, uri if kind == "element" else "")].append((uri, row, value))

    for (kind, name, _), entries in seen.items():
        if kind == "element":
            # Repeating a name with different ids is how fallback locators are written:
            # `read_elements` gathers them into one list. Repeating the whole row is only
            # untidy: it runs the same, but a failed lookup retries those ids twice.
            repeated = Counter(value for _, _, value in entries)
            rows = [(u, r) for u, r, value in entries if repeated[value] > 1]
        else:
            rows = [(u, r) for u, r, _ in entries]

        if len(rows) < 2:
            continue

        code = f"duplicate-{kind.replace(' ', '-')}"
        for uri, row in rows:
            yield _diag(
                uri,
                row,
                WARNING,
                code,
                f"Duplicate {kind} {name!r}, see {_elsewhere(uri, row, rows)}",
            )


# `case_kind`: a test case wraps the others when its name ends with one of these, in any case.
_WRAPPERS = (
    (("suite", "setup"), "suite setup"),
    (("suite", "teardown"), "suite teardown"),
    (("setup",), "test setup"),
    (("teardown",), "test teardown"),
)


def _wrapper_duplicates(ast: AST) -> Iterator[_Keyed]:
    first: dict[str, Block] = {}
    # A name defined in several files is one test case: `merge_dicts` keeps the later, so the
    # wrapper check never sees two of them.
    named = {case.name: case for case in ast.test_cases}
    for case in named.values():
        words = tuple(case.name.casefold().split())
        kind = next((label for suffix, label in _WRAPPERS if words[-len(suffix) :] == suffix), None)
        if kind is None:
            continue
        if kind not in first:
            first[kind] = case
            continue
        yield _diag(
            case.uri,
            case.start_row,
            ERROR,
            "duplicate-wrapper",
            f"More than one {kind}: {first[kind].name!r} and {case.name!r}, and optics stops "
            f"the run with E0503. A test case whose name ends with the {kind} words is the {kind}",
        )


def _elsewhere(uri: str, row: int, rows: list[tuple[str, int]]) -> str:
    """The other rows carrying the same value, named as a person would look them up."""
    others: dict[str, list[int]] = defaultdict(list)
    for other_uri, other_row in rows:
        if (other_uri, other_row) != (uri, row):
            others[other_uri].append(other_row)

    parts = []
    # This file first, and named only when it is not this one.
    for other, lines in sorted(others.items(), key=lambda pair: pair[0] != uri):
        listed = ", ".join(str(line) for line in lines)
        where = f"line {listed}" if len(lines) == 1 else f"lines {listed}"
        parts.append(where if other == uri else f"{other.rsplit('/', 1)[-1]} {where}")
    return ", ".join(parts)


def _duplicate_errors(ast: AST) -> Iterator[_Keyed]:
    """`_load_error_definitions` merges every file into one dict keyed by code, so unlike
    elements these clash across files: a repeated code overwrites wherever it sits, and
    two rows matching the same text both fire on it."""
    for key, kind in ((attrgetter("code"), "error code"), (attrgetter("match"), "match string")):
        seen: dict[str, list[ErrorDefinition]] = defaultdict(list)
        for error in ast.error_definitions:
            if value := key(error):
                seen[value].append(error)

        for value, rows in seen.items():
            pairs = [(e.uri, e.row) for e in rows]
            for error in rows if len(rows) > 1 else ():
                yield _diag(
                    error.uri,
                    error.row,
                    WARNING,
                    f"duplicate-{kind.replace(' ', '-')}",
                    f"Duplicate {kind} {value!r}, see {_elsewhere(error.uri, error.row, pairs)}",
                )


def _incomplete_errors(ast: AST) -> Iterator[_Keyed]:
    """A row needs both columns; `read_error_definitions` silently drops it otherwise."""
    for error in ast.error_definitions:
        if not (error.code and error.match):
            missing = "error_code" if not error.code else "match_string"
            yield _diag(
                error.uri,
                error.row,
                WARNING,
                "error-definition-incomplete",
                f"Row has no {missing}, so it never matches",
            )


def declares_at(step_name: str | None, count: int) -> set[int]:
    """Which params of a step bind a name rather than read one."""
    where = _DECLARES.get(slug(step_name))
    # A Run Loop with one param after its target counts, and the count is read, not bound.
    if slug(step_name) == "run loop" and count == 2:
        where = None
    return (set(range(*where.indices(count))) if where else set()) | {STORE_AS}


def module_args(step_name: str | None, count: int) -> set[int]:
    """Which params of a step name a module to run, given how many it was given."""
    name = slug(step_name)
    if name in ("run loop", "execute module"):
        return {0}
    if name == "condition":
        # Condition, target pairs, with a bare else-target last when the count is odd.
        return set(range(1, count, 2)) | ({count - 1} if count % 2 else set())
    return set()


def runs_at(step_name: str | None, count: int) -> set[int]:
    """As `module_args`, plus a `Condition`'s own condition slots: each runs a module to
    ask whether it passed."""
    return set(range(count)) if slug(step_name) == "condition" else module_args(step_name, count)


def module_refs(ast: AST, catalog: Catalog | None = None) -> Iterator[tuple[str, int, str]]:
    """Every place a module is named: a test case step, or a param that runs one."""
    for test_case in ast.test_cases:
        for step in test_case.steps:
            if step.step_name:
                yield test_case.uri, step.row, step.step_name

    for module in ast.modules:
        for step in module.steps:
            runs = module_args(step.step_name, free_count(step.params))
            for at, value in slots(step.step_name, step.params, catalog):
                if at in runs:
                    yield module.uri, step.row, value


def module_conditions(ast: AST) -> Iterator[tuple[str, int, str]]:
    """`Condition` cells that name a module to run, with the `!` stripped as
    `_is_module_condition` strips it. Validation ignores these because a condition may be
    an expression instead, but the ones that do name a module are real call sites."""
    for module in ast.modules:
        for step in module.steps:
            if slug(step.step_name) != "condition":
                continue

            # Whatever is not a target is a condition, the bare else-target included.
            targets = module_args(step.step_name, free_count(step.params))
            for i, param in enumerate(p for p in step.params if stored_name(p) is None):
                if i not in targets:
                    yield module.uri, step.row, param.removeprefix("!").strip()


def _unknown_modules(ast: AST, catalog: Catalog | None) -> Iterator[_Keyed]:
    known = {b.name for b in ast.modules}

    for uri, row, name in module_refs(ast, catalog):
        # A whole `${name}` is expanded through the elements store before the keyword runs, so
        # what it names is a value only the run knows; `element-not-found` checks the name.
        if name not in known and not VAR.fullmatch(name):
            yield _diag(
                uri,
                row,
                ERROR,
                "module-not-found",
                f"Module {name!r} not found",
            )


def _popup_modules(ast: AST) -> Iterator[_Keyed]:
    known = {b.name for b in ast.modules}
    for rule in ast.popup_rules:
        if rule.module not in known:
            yield _diag(
                rule.uri,
                rule.row,
                ERROR,
                "module-not-found",
                f"Module {rule.module!r} not found, and the popup rule {rule.name!r} runs it when its popup comes up",
            )


def _bindings(ast: AST, catalog: Catalog | None) -> Iterator[tuple[Block, Step, int, str]]:
    for module in ast.modules:
        for step in module.steps:
            binds = declares_at(step.step_name, free_count(step.params))
            for at, value in slots(step.step_name, step.params, catalog):
                if at in binds and value:
                    yield module, step, at, _bare(value)


def declarations(ast: AST, catalog: Catalog | None = None) -> Iterator[tuple[str, int, str]]:
    """Every place a name is bound at run time, as uri, row, name."""
    for module, step, _, name in _bindings(ast, catalog):
        yield module.uri, step.row, name


def declared(ast: AST, catalog: Catalog | None = None) -> set[str]:
    """Names bound at run time rather than defined in an elements csv."""
    return {name for _, _, name in declarations(ast, catalog)}


def substitutes_at(step_name: str | None, count: int) -> set[int]:
    """The runner substitutes inside every param but declared names; these keywords do their own."""
    name = slug(step_name)
    if name == "evaluate":
        return {1}  # the expression — `_compute_expression`
    if name == "read data":
        return {2}  # the query — `_resolve_query_vars`
    if name == "condition":
        # Whatever is not a target is a condition, and `_resolve_condition` substitutes it.
        return set(range(count)) - module_args(step_name, count)
    return set(range(count)) - declares_at(step_name, count)


def element_refs(ast: AST, catalog: Catalog | None = None) -> Iterator[tuple[str, int, str]]:
    """Every ${name} a module step actually resolves, as uri, row, name.

    Not the step-name cell: the runner looks that up in `keyword_map`, so a `${ref}` there is
    a missing keyword rather than a missing element.
    """
    for module in ast.modules:
        for row, name in _refs_in(module, catalog):
            yield module.uri, row, name


def _refs_in(module: Block, catalog: Catalog | None) -> Iterator[tuple[int, str]]:
    for step in module.steps:
        count = free_count(step.params)
        binds = declares_at(step.step_name, count)
        embeds = substitutes_at(step.step_name, count)

        for at, cell in slots(step.step_name, step.params, catalog):
            # A declaring keyword names its target, it does not reference it.
            if at in binds:
                continue
            if whole := VAR.fullmatch(cell):
                yield step.row, whole.group(1)
            elif at in embeds:
                for name in EMBEDDED_VAR.findall(cell):
                    yield step.row, name


def undefined(ast: AST, catalog: Catalog | None = None) -> set[str]:
    """Names read but never defined: what element-not-found reports."""
    known = {e.name for e in ast.elements} | declared(ast, catalog)
    return {name for _, _, name in element_refs(ast, catalog) if name not in known}


def _unknown_elements(ast: AST, catalog: Catalog | None) -> Iterator[_Keyed]:
    known = {e.name for e in ast.elements} | declared(ast, catalog)

    for uri, row, name in element_refs(ast, catalog):
        if name not in known:
            yield _diag(
                uri,
                row,
                ERROR,
                "element-not-found",
                f"{name!r} is not a defined element or variable",
            )


# The keywords that `int()` their timeout before doing anything, so `any` in its place is the
# failure a shifted cell makes.
_INT_TIMEOUT = {
    "assert presence": "timeout_str",
    "assert visibility": "timeout_str",
    "validate element": "timeout",
    "validate screen": "timeout",
    "is element": "timeout",
}
_RULE_KEYWORDS = {"assert presence", "assert visibility", "validate element", "validate screen"}
_ELEMENT_STATES = ("visible", "invisible", "enabled", "disabled", "checked", "unchecked")


def _bad_value(keyword: str, param: str, value: str) -> tuple[int, str] | None:
    """What optics refuses or ignores in a literal value, as severity and message."""
    if param == "rule" and keyword in _RULE_KEYWORDS and value.lower() not in ("any", "all"):
        return ERROR, f"rule {value!r} is not 'any' or 'all', and optics stops the step with E0205"
    if _INT_TIMEOUT.get(keyword) == param:
        try:
            int(value)
        except ValueError:
            return ERROR, f"{param} {value!r} is not a whole number of seconds, and `int()` fails on it"
    if param == "element_state" and keyword == "is element" and value.lower() not in _ELEMENT_STATES:
        return ERROR, f"element_state {value!r} is not one of {', '.join(_ELEMENT_STATES)}, and optics stops the step with E0403"
    if param == "direction" and keyword == "scroll" and value not in ("up", "down", "left", "right"):
        return WARNING, f"direction {value!r} is not up, down, left or right, so optics logs it and scrolls nowhere"
    return None


def _split_params(
    tokens: list[str], keyword: Keyword
) -> tuple[list[str], set[str], list[str]]:
    """Positional, `name=value`, and any name given twice, as `split_params_by_signature`
    splits them. A key naming no parameter stays positional: that is what keeps a locator
    strategy — `text=Login`, `css=…`, `id=…` — the element rather than a misspelt param."""
    positional: list[str] = []
    named: set[str] = set()
    repeated: list[str] = []
    by_name = named_at(keyword.params, tokens)
    for i, token in enumerate(tokens):
        if stored_name(token) is not None:
            continue
        if i in by_name:
            if by_name[i] in named:
                repeated.append(by_name[i])
            named.add(by_name[i])
            continue
        positional.append(token)
    return positional, named, repeated


def _unknown_steps(ast: AST, catalog: Catalog) -> Iterator[_Keyed]:
    # Raw names: `get_module_definition` is a plain dict lookup, so case matters.
    modules = {m.name for m in ast.modules}

    for module in ast.modules:
        for step in module.steps:
            if not step.step_name:
                continue

            # A step calls a keyword or, for nested modules, another module. Only the
            # keyword half is normalised: the runner looks a module up by its raw name.
            # `step.raw` is the scalar the catalog split params off. A module wins over
            # that split: `Sleep Well` is the module, not `Sleep` with a param, and the
            # runner resolves it the same way.
            if step.step_name in modules or (step.raw or "") in modules:
                continue

            keyword = catalog.get(slug(step.step_name))
            if keyword is None:
                yield _diag(
                    module.uri,
                    step.row,
                    ERROR,
                    "keyword-not-found",
                    f"{step.step_name!r} is not a keyword or module",
                )
                continue

            if slug(step.step_name) in FACADE_ONLY:
                yield _diag(
                    module.uri,
                    step.row,
                    ERROR,
                    "keyword-not-found",
                    f"{step.step_name!r} is a Python SDK method only: the runner has no such keyword and "
                    "stops the step with E0402",
                )
                continue

            positional, named, repeated = _split_params(step.params, keyword)

            # By position and by name fails the bind; a name written twice just takes the last.
            clashes = [(n, "more than once; the last wins", WARNING) for n in repeated]
            clashes += [
                (n, "both by position and by name", ERROR)
                for n in named
                if keyword.params.index(n) < len(positional)
            ]
            for name, why, severity in clashes:
                yield _diag(
                    module.uri, step.row, severity, "keyword-param-repeated", f"{name!r} is given {why}"
                )

            filled = set(keyword.params[: len(positional)]) | named
            missing = [n for n in keyword.params[: keyword.required] if n not in filled]
            most = None if keyword.variadic else len(keyword.params)
            detail = None
            if missing:
                detail = f"needs {', '.join(map(repr, missing))}"
            elif most is not None and len(positional) > most:
                detail = f"takes {keyword.required}-{most} params, got {len(positional)}"
            if detail:
                yield _diag(
                    module.uri, step.row, ERROR, "keyword-arity", f"{step.step_name!r} {detail}"
                )

            for slot, value in slots(step.step_name, step.params, catalog):
                if 0 <= slot < len(keyword.params) and "${" not in value and (value := value.strip()):
                    if found := _bad_value(slug(step.step_name), keyword.params[slot], value):
                        yield _diag(module.uri, step.row, found[0], "keyword-param-value", f"{step.step_name!r} {found[1]}")

            for param in step.params:
                name = stored_name(param)
                if name == "":
                    yield _diag(module.uri, step.row, ERROR, "store-as-empty",
                                "store_as needs a name, e.g. store_as=balance")
                elif name and not keyword.returns:
                    yield _diag(module.uri, step.row, ERROR, "store-as-no-value",
                                f"{step.step_name!r} returns no value, so store_as has nothing to keep")


def validate(ast: AST, catalog: Catalog | None = None) -> dict[str, list[Finding]]:
    rules = [
        _hygiene,
        _duplicates,
        _wrapper_duplicates,
        partial(_unknown_modules, catalog=catalog),
        _popup_modules,
        partial(_unknown_elements, catalog=catalog),
        _duplicate_errors,
        _incomplete_errors,
    ]
    if catalog is not None:
        rules.append(partial(_unknown_steps, catalog=catalog))

    found: dict[str, list[Finding]] = defaultdict(list)
    for rule in rules:
        for uri, diagnostic in rule(ast):
            found[uri].append(diagnostic)
    return dict(found)

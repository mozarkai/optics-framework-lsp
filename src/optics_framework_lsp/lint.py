# One suite in, every finding out.
#
# This exists because a caller validating an upload needs a *complete* answer, and LSP push
# diagnostics never say "that is all of them". Editors get the same rules over the protocol.
#
# Imports nothing from `lsprotocol` or `pygls` — that is the point, and a test enforces it:
# `import lsprotocol.types` alone costs ~290ms, which a per-call process would pay every time.

from __future__ import annotations

from collections import Counter
from pathlib import Path

from .keyword_catalog import CATALOG, Catalog
from .parser.ast import AST
from .parser import SUITE, parse_sources
from .parser.popup_parser import is_popup_rules
from .validation import ERROR, SOURCE, WARNING, validate

_SEVERITY = {ERROR: "error", WARNING: "warning"}


def parse(files: list[tuple[str, str]]) -> dict:
    """What one suite says, for a caller that has to store it rather than judge it.

    The other half of `report`: same files, same readers, different question. `analyzed` and
    `skipped` say which of them were read, so a caller can tell an empty suite from an
    upload that held no suite at all.
    """
    ast = parse_sources(files)
    return {
        "analyzed": ast.kinds,
        "skipped": sorted(name for name, _ in files if name not in ast.kinds),
        "suite": _suite_of(ast),
    }


def _suite_of(ast: AST) -> dict:
    """The suite itself, split as the runner splits it.

    Named exactly once each, because that is what the runner runs: a block redefined in a
    later file replaces the earlier one (`add_module_definition` assigns), while an element
    repeated gathers its locators into the one list `resolve_with_fallback` tries in turn.
    """
    elements: dict[str, list[str]] = {}
    for element in ast.elements:
        elements.setdefault(element.name, []).extend(l.text for l in element.locators)

    return {
        "testCases": {b.name: [s.step_name for s in b.steps] for b in ast.test_cases},
        "modules": {
            b.name: [{"keyword": s.step_name, "params": s.params} for s in b.steps]
            for b in ast.modules
        },
        "elements": elements,
        # The names an api's `extract` binds while the suite runs, rather than a file
        # declaring them. Listed as well as included above because `${name}` reads them
        # identically, while a caller storing the suite has nothing to store for them.
        "runtime": sorted(name for name, locators in elements.items() if not locators),
        # Enough to send the requests, not just to know what they bind — and shaped as
        # `read_api_data` reads it, so a caller can write the file back out.
        "apiCollections": ast.api_collections,
        # Keyed by code as `_load_error_definitions` keys it, so a code written twice is the
        # later row. An incomplete row is dropped, as `read_error_definitions` drops it.
        "errorDefinitions": {
            error.code: {
                "match": error.match,
                "description": error.description,
                "severity": error.severity,
            }
            for error in ast.error_definitions
            if error.code and error.match
        },
    }


def report(files: list[tuple[str, str]], catalog: Catalog | None = CATALOG) -> dict:
    """Every finding for one suite, as a caller wants it on the wire.

    Findings are sorted by (file, row) so a caller need not re-sort, and `row` is 1-based
    while `range` is 0-based — the two conventions callers ask for.
    """
    ast = parse_sources(files)

    diagnostics = sorted(
        (
            {
                "uri": uri,
                "severity": _SEVERITY[finding.severity],
                "code": finding.code,
                "message": finding.message,
                "row": finding.row,
                "range": {
                    "startLine": finding.line,
                    "startColumn": 0,
                    "endLine": finding.line + 1,
                    "endColumn": 0,
                },
                "source": SOURCE,
            }
            for uri, findings in validate(ast, catalog).items()
            for finding in findings
        ),
        key=lambda diagnostic: (diagnostic["uri"], diagnostic["row"]),
    )

    return {
        # A summary of the list, not a decision: which severities block is the caller's policy.
        "status": "FAIL" if any(d["severity"] == "error" for d in diagnostics) else "PASS",
        # What each file's contents made it, and everything we could not read. Without
        # the second, a file the framework also ignores reads as a clean one.
        "analyzed": ast.kinds,
        "skipped": sorted(name for name, _ in files if name not in ast.kinds),
        "diagnostics": diagnostics,
    }


def walk(root: Path) -> list[tuple[str, str]]:
    """Every suite file under `root`, named relative to it so two files of the same
    basename in different folders stay distinct.

    Dot folders are skipped, the same rule the server applies: a project's `.venv` holds
    optics-framework's own sample csvs, which would invent names the project does not have.
    """
    found = []
    for parent, folders, files in root.walk():
        folders[:] = sorted(folder for folder in folders if not folder.startswith("."))
        for name in sorted(files):
            if name.lower().endswith(SUITE) or is_popup_rules(name):
                path = parent / name
                found.append((str(path.relative_to(root)), path.read_text(errors="replace")))
    return found


def as_text(body: dict) -> str:
    """The report for a person rather than a caller: one line per finding, then a summary."""
    counts = Counter(d["severity"] for d in body["diagnostics"])
    summary = (
        f"{body['status']}  {len(body['analyzed'])} files analysed, "
        f"{counts['error']} errors, {counts['warning']} warnings"
    )
    if body["skipped"]:
        summary += f"  ({len(body['skipped'])} skipped: {', '.join(body['skipped'])})"

    lines = [
        f"{d['uri']}:{d['row']}: {d['severity']}: {d['code']}: {d['message']}"
        for d in body["diagnostics"]
    ]
    return "\n".join([*lines, summary])

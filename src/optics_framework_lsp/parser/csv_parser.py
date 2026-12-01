# File kind comes from headers, not filename

from __future__ import annotations

import csv
import io
from collections.abc import Iterable

from .ast import AST, Block, Element, ErrorDefinition, Locator, SourceIssue, Step

_Row = tuple[list[str], int]


def _parse_rows(content: str) -> tuple[list[_Row], list[str]]:
    # `csv.reader` is already lenient about stray quotes and column counts.
    text = content.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    reader = csv.reader(io.StringIO(text, newline=""))
    return [(cells, reader.line_num) for cells in reader if any(c.strip() for c in cells)], text.split("\n")


def spans(line: str) -> list[tuple[int, int]]:
    """Where each field's text sits in its line, quotes and padding trimmed off."""
    spans, quoted, start = [], False, 0
    # The added comma flushes the last field without needing a second pass.
    for i, char in enumerate(line + ","):
        if char == '"':
            quoted = not quoted
        elif char == "," and not quoted:
            text = line[start:i]
            spans.append((start + len(text) - len(text.lstrip()), start + len(text.rstrip())))
            start = i + 1
    return spans


def sheet(text: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """The header names, lowercased, and each body row as its 0-based line and cells."""
    lines = text.splitlines()
    header = next((i for i, line in enumerate(lines) if line.strip()), None)
    if header is None:
        return [], []

    def cells(line: str) -> list[str]:
        return [f.strip() for f in next(csv.reader(io.StringIO(line)), [])]

    return (
        [h.lower() for h in cells(lines[header])],
        [(i, cells(line)) for i, line in enumerate(lines) if line.strip() and i != header],
    )


def row_names(headers: list[str], count: int) -> list[str]:
    """The header, extended over a row with more cells than it names as `csv_rows` does:
    `param_2` continues as `param_3`, a column whose name has no number as `name#1`."""
    last = headers[-1] if headers else ""
    stem = last.rstrip("0123456789")
    digits = last[len(stem) :]
    names = list(headers)
    n = 0
    while len(names) < count:
        n += 1
        name = f"{stem}{int(digits) + n}" if digits else f"{last}#{n}"
        if name not in names:
            names.append(name)
    return names


def is_element_id_column(header: str) -> bool:
    """`Element_ID`, `Element_ID_xpath`, `Element ID 2`: each holds one locator."""
    return "".join(header.split()).lower().startswith("element_id")


def filled_params(values: list[str], headers: list[str]) -> list[int]:
    """The columns `read_modules` hands the keyword: `param_*` and the cells that continue
    one, non-blank, in order. A `notes` or trailing unnamed column never reaches it, and a
    blank cell holds no place, so a param's index is its position in this list."""
    names = row_names(headers, len(values))
    return [i for i, name in enumerate(names) if name.startswith("param_") and i < len(values) and values[i]]


def parse_csv_sources(files: Iterable[tuple[str, str]]) -> AST:
    ast = AST()

    for uri, content in files:
        rows, lines = _parse_rows(content)
        if not rows:
            continue

        (header_cells, _), *body = rows
        # Lowercased, as `read_csv_headers` does: the shipped samples all write
        # `Element_Name,Element_ID`, and classification is case-insensitive.
        headers = [h.strip().lower() for h in header_cells]

        # `read_csv_headers` classifies on the first line alone, split at every comma, so a quoted
        # header or a blank first line is a file optics does not recognise, however `csv` reads it.
        named = {h.strip().lower() for h in lines[0].strip().split(",")}
        is_test_case_csv = {"test_case", "test_step"} <= named
        is_module_csv = {"module_name", "module_step"} <= named
        is_element_csv = "element_name" in named and any(map(is_element_id_column, named))
        is_error_csv = {"error_code", "match_string"} <= named

        # `_identify_csv_content` stops the run on an elements file whose locator column is not
        # named `Element_ID...`, instead of reading it as test data.
        if "element_name" in named and not is_element_csv and any(
            h != "element_name" and h.startswith("element_") for h in named
        ):
            ast.issues.append(SourceIssue(uri=uri, row=rows[0][1], kind="csv-misnamed-elements-header"))
            continue

        # Unrecognised CSVs (test data, device caps) have schemas we don't know.
        if not (is_test_case_csv or is_module_csv or is_element_csv or is_error_csv):
            continue

        # Every kind the header matched, as `_identify_csv_content` returns a set of
        # them: a header naming both `test_step` and `module_step` really is both files,
        # and the body loop below already fills both lists.
        ast.kinds[uri] = ",".join(
            kind
            for kind, matched in (
                ("test_cases", is_test_case_csv),
                ("modules", is_module_csv),
                ("elements", is_element_csv),
                ("error_definitions", is_error_csv),
            )
            if matched
        )

        # Rows sharing a name are one block wherever they sit: `read_test_cases` and
        # `read_modules` key by name, so rows split by another block still merge.
        test_cases: dict[str, Block] = {}
        modules: dict[str, Block] = {}

        for cells, row in body:
            values = [v.strip() for v in cells]
            # `csv_rows` pads a short row and continues the last column over a long one, so
            # neither is a fault: a row without its name or step is skipped by every reader.
            names = row_names(headers, len(values))
            row_cells = dict(zip(names, values))

            if is_test_case_csv:
                name = row_cells.get("test_case")
                # The step column and the cells that continue it are each a step.
                steps = [row_cells.get(n) for n in ("test_step", *(f"test_step#{i}" for i in range(1, len(values))))]

                if name and any(steps):
                    if name not in test_cases:
                        test_cases[name] = Block(name=name, uri=uri, start_row=row)
                        ast.test_cases.append(test_cases[name])
                    test_cases[name].steps.extend(Step(step_name=step, row=row) for step in steps if step)

            if is_module_csv:
                name = row_cells.get("module_name")
                step_name = row_cells.get("module_step")

                if name and step_name:
                    if name not in modules:
                        modules[name] = Block(name=name, uri=uri, start_row=row)
                        ast.modules.append(modules[name])
                    args = [values[i] for i in filled_params(values, headers)]
                    cells = [values[i] if i < len(values) else "" for i, n in enumerate(names) if n.startswith("param_")]
                    if "" in cells[: max((i + 1 for i, c in enumerate(cells) if c), default=0)]:
                        ast.issues.append(SourceIssue(uri=uri, row=row, kind="csv-blank-param-cell"))
                    modules[name].steps.append(
                        Step(step_name=step_name, row=row, params=args)
                    )

            if is_element_csv:
                name = row_cells.get("element_name")
                # Every `element_id*` column holds a locator, and `read_elements` keeps
                # them all: a row can carry an xpath and a text fallback side by side.
                places = spans(lines[row - 1] if row <= len(lines) else "")
                locators = [
                    Locator(cell, *(places[i] if i < len(places) else (0, 0)), row=row)
                    for i, header in enumerate(names)
                    if is_element_id_column(header) and (cell := values[i] if i < len(values) else "")
                ]

                if not name or not locators:
                    continue

                ast.elements.append(
                    Element(name=name, locators=locators, uri=uri, row=row)
                )

            if is_error_csv:
                code = row_cells.get("error_code", "")
                match = row_cells.get("match_string", "")
                if code or match:
                    ast.error_definitions.append(
                        ErrorDefinition(
                            code=code,
                            match=match,
                            uri=uri,
                            row=row,
                            description=row_cells.get("description", ""),
                            severity=row_cells.get("severity", ""),
                        )
                    )

    return ast

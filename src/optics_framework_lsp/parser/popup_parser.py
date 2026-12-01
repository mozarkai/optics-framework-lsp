# popup_rules.json: read as `read_popup_rules` and `PopupRule` read it, which stop the run with
# E0501 on anything they cannot read. Found by name, since JSON has no header to sniff.

from __future__ import annotations

import json
import re

from .ast import AST, PopupRuleRef, SourceIssue

FILE = "popup_rules.json"

_CHECKS = ("on_failure", "before_every_step")
_THEN = ("retry_step", "fail_step", "stop_run")
_ACTIONS = ("tap", "back", "alert", "module", "none")


def is_popup_rules(uri: str) -> bool:
    return uri.replace("\\", "/").rsplit("/", 1)[-1] == FILE


def _row(content: str, name: object) -> int:
    """The line a rule's name is written on, else the first."""
    if isinstance(name, str):
        found = re.search(r'"name"\s*:\s*' + re.escape(json.dumps(name)), content)
        if found:
            return content.count("\n", 0, found.start()) + 1
    return 1


def _string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _rule_problems(rule: dict) -> list[str]:
    """What `PopupRule` refuses, as `field: reason`."""
    problems: list[str] = []
    if not isinstance(rule.get("name"), str):
        problems.append("name: Field required")
    if rule.get("check", "on_failure") not in _CHECKS:
        problems.append(f"check: Input should be {' or '.join(map(repr, _CHECKS))}")
    if rule.get("then", "retry_step") not in _THEN:
        problems.append(f"then: Input should be {' or '.join(map(repr, _THEN))}")

    detect = rule.get("detect")
    if not isinstance(detect, dict):
        problems.append("detect: Field required")
    else:
        text = detect.get("text_contains") or []
        if not isinstance(text, list) or not all(isinstance(t, str) for t in text):
            problems.append("detect.text_contains: Input should be a list of strings")
        elif not (any(t.strip() for t in text) or _string(detect.get("resource_id")) or _string(detect.get("xpath"))):
            problems.append("detect: detect needs text_contains, resource_id or xpath")

    action = rule.get("action", {})
    if not isinstance(action, dict):
        problems.append("action: Input should be an object")
        action = {}
    kind = action.get("type", "none")
    if kind not in _ACTIONS:
        problems.append(f"action.type: Input should be {', '.join(map(repr, _ACTIONS))}")
    elif kind in ("tap", "alert", "module") and not action.get("target"):
        problems.append(f"action: action '{kind}' needs a target")

    if not rule.get("sensitive") and rule.get("then", "retry_step") == "retry_step" and kind == "none":
        problems.append("retry_step needs an action that dismisses the popup")
    for key in ("max_per_step", "max_per_run"):
        if key in rule and not (isinstance(rule[key], int) and not isinstance(rule[key], bool) and rule[key] >= 1):
            problems.append(f"{key}: Input should be greater than or equal to 1")
    return problems


def parse_popup_sources(files: list[tuple[str, str]]) -> AST:
    ast = AST()
    for uri, content in files:
        ast.kinds[uri] = "popup_rules"
        try:
            raw = json.loads(content)
        except json.JSONDecodeError as error:
            ast.issues.append(SourceIssue(uri=uri, row=error.lineno, kind="popup-rules-invalid", detail=f"cannot read popup rules ({error.msg})"))
            continue

        if not isinstance(raw, list):
            ast.issues.append(SourceIssue(uri=uri, row=1, kind="popup-rules-invalid", detail="popup_rules: expected a list of rules"))
            continue

        names: list[str] = []
        for index, rule in enumerate(raw):
            if not isinstance(rule, dict):
                ast.issues.append(SourceIssue(uri=uri, row=1, kind="popup-rules-invalid", detail=f"popup_rules.{index}: Input should be an object"))
                continue
            row = _row(content, rule.get("name"))
            label = f"popup_rules[{rule['name']!r}]" if isinstance(rule.get("name"), str) else f"popup_rules.{index}"
            for problem in _rule_problems(rule):
                ast.issues.append(SourceIssue(uri=uri, row=row, kind="popup-rules-invalid", detail=f"{label}.{problem}"))

            if isinstance(rule.get("name"), str):
                names.append(rule["name"])
                action = rule.get("action")
                if isinstance(action, dict) and action.get("type") == "module" and isinstance(action.get("target"), str):
                    ast.popup_rules.append(PopupRuleRef(name=rule["name"], uri=uri, row=row, module=action["target"]))

        if len(set(names)) != len(names):
            ast.issues.append(SourceIssue(uri=uri, row=1, kind="popup-rules-invalid", detail="popup_rules: rule names must be unique"))
    return ast

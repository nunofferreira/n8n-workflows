#!/usr/bin/env python3
"""Validate exported n8n workflow JSON files before they are committed or shipped.

Usage:
    python scripts/validate_workflows.py [PATH ...]

With no arguments, every *.json file under ./workflows is checked (recursively).
Exits 1 if any file has an error. Standard library only.

Checks:
  * valid JSON with the expected top-level shape (name, nodes, connections)
  * "active" is false, "pinData" is empty
  * no instance-specific identifiers (meta.instanceId, workflow id, settings.errorWorkflow)
  * no leftover test-run data (request headers, webhook test URLs, browser/shell user agents)
  * no hard-coded secrets (known token formats, literal values in secret-named fields)
  * credential references are {"id": null, "name": <placeholder>}, never a database id
  * connections reference real nodes and every non-trigger node is wired in
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = REPO_ROOT / "workflows"

PLACEHOLDER_RE = re.compile(r"(REPLACE|CHANGE[_-]?ME|YOUR[_-]|PLACEHOLDER|EXAMPLE|<[^>]+>)", re.I)

# Known credential formats that must never appear in a workflow file.
SECRET_PATTERNS = {
    "GitHub token": re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
    "Slack token": re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    "Slack webhook URL": re.compile(r"hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]+"),
    "Anthropic key": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    "OpenAI-style key": re.compile(r"\bsk-(proj-)?[A-Za-z0-9]{32,}"),
    "AWS access key": re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "Private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "Bearer token": re.compile(r"Bearer\s+[A-Za-z0-9._-]{24,}"),
}

# Literal assignments in Code nodes, e.g. const API_KEY = 'abc123'.
# The string literal must be the whole right-hand side, so `has_secret = 'x' in d` or
# `token = 'Bearer ' + value` are not flagged, while `const API_KEY = 'abc123';` still is.
CODE_SECRET_RE = re.compile(
    r"""\b(?P<name>[A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|API_?KEY)[A-Z0-9_]*)\s*=(?!=)\s*"""
    r"""[rRbBuU]?(?P<q>['"`])(?P<value>[^'"`\n]+)(?P=q)\s*(?=$|[;,)\]}]|#|//)""",
    re.I | re.M,
)
# Parameter names that must hold an expression or placeholder, never a literal value.
SECRET_KEY_RE = re.compile(r"(secret|password|passwd|token|api[_-]?key|auth[_-]?key)$", re.I)

# Leftovers from test executions / pinned data.
LEFTOVER_PATTERNS = {
    "browser/shell user agent": re.compile(r"(Mozilla/\d|PowerShell/\d|curl/\d|PostmanRuntime)"),
    "webhook test URL": re.compile(r"/webhook-test/"),
    "captured request header": re.compile(r'"(user-agent|x-forwarded-for|x-real-ip|cookie)"\s*:', re.I),
    "captured execution mode": re.compile(r'"executionMode"\s*:'),
    "placeholder test API": re.compile(r"jsonplaceholder\.typicode\.com"),
}

GENERIC_NAMES = {"my workflow", "my workflow 2", "untitled", "new workflow"}


def is_trigger(node: dict) -> bool:
    t = node.get("type", "")
    return t.endswith("Trigger") or t.endswith(".webhook") or t.endswith(".formTrigger")


def walk_params(value: Any, path: str = "") -> Iterator[tuple[str, str, Any]]:
    """Yield (path, key, value) for every key/value pair in nested parameters."""
    if isinstance(value, dict):
        for k, v in value.items():
            p = f"{path}.{k}" if path else k
            yield p, k, v
            yield from walk_params(v, p)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from walk_params(v, f"{path}[{i}]")


def check_workflow(path: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [f"not valid UTF-8"], []
    try:
        wf = json.loads(raw)
    except json.JSONDecodeError as exc:
        return [f"invalid JSON: {exc}"], []
    if not isinstance(wf, dict):
        return ["top level must be a JSON object"], []

    # ---- shape ---------------------------------------------------------------
    name = wf.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("missing workflow name")
    elif name.strip().lower() in GENERIC_NAMES:
        errors.append(f'generic workflow name "{name}"; give it a descriptive name')

    nodes = wf.get("nodes")
    connections = wf.get("connections")
    if not isinstance(nodes, list) or not nodes:
        errors.append('"nodes" must be a non-empty list')
        nodes = []
    if not isinstance(connections, dict):
        errors.append('"connections" must be an object')
        connections = {}

    # ---- hygiene ---------------------------------------------------------------
    if wf.get("active") is not False:
        errors.append(f'"active" must be false (found {wf.get("active")!r})')
    if wf.get("pinData") not in (None, {}):
        errors.append('"pinData" must be empty ({}); remove saved test data')
    if isinstance(wf.get("meta"), dict) and "instanceId" in wf["meta"]:
        errors.append("meta.instanceId present; strip instance identifiers")
    if "id" in wf:
        errors.append('top-level workflow "id" present; it is instance-specific')
    if "versionId" in wf:
        warnings.append('"versionId" present; it is instance-specific and can be dropped')
    settings = wf.get("settings") or {}
    if isinstance(settings, dict) and settings.get("errorWorkflow"):
        errors.append(
            f'settings.errorWorkflow is hard-coded ({settings["errorWorkflow"]!r}); '
            "remove it and set the error workflow after import"
        )

    for label, rx in LEFTOVER_PATTERNS.items():
        m = rx.search(raw)
        if m:
            errors.append(f"leftover test data ({label}): {m.group(0)!r}")

    for label, rx in SECRET_PATTERNS.items():
        if rx.search(raw):
            errors.append(f"possible hard-coded secret: {label}")

    # ---- nodes -----------------------------------------------------------------
    names: dict[str, dict] = {}
    for i, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(f"nodes[{i}] is not an object")
            continue
        n = node.get("name")
        for field in ("name", "type", "typeVersion", "position", "parameters"):
            if field not in node:
                errors.append(f'node {n or i!r} is missing "{field}"')
        if not isinstance(n, str):
            continue
        if n in names:
            errors.append(f"duplicate node name {n!r}")
        names[n] = node

        if node.get("disabled"):
            warnings.append(f"node {n!r} is disabled")

        for cred_type, ref in (node.get("credentials") or {}).items():
            if not isinstance(ref, dict) or not ref.get("name"):
                errors.append(f"node {n!r}: credential {cred_type} needs a placeholder name")
            elif ref.get("id"):
                errors.append(
                    f"node {n!r}: credential {cred_type} references database id {ref['id']!r}; "
                    'use "id": null with the placeholder name'
                )
            elif "id" not in ref:
                # Without an explicit null id, n8n's importer binds the first credential of
                # this type instead of resolving by name (observed on n8n 2.47.7).
                errors.append(f'node {n!r}: credential {cred_type} must set "id": null so import resolves it by name')

        for p, key, value in walk_params(node.get("parameters") or {}):
            if not isinstance(value, str) or not value:
                continue
            if SECRET_KEY_RE.search(key) and not value.startswith("=") and not PLACEHOLDER_RE.search(value):
                errors.append(f"node {n!r}: parameter {p} holds a literal secret-like value")
            if key in ("jsCode", "pythonCode", "code"):
                for m in CODE_SECRET_RE.finditer(value):
                    literal = m.group("value")
                    if m.group("q") == "`" and "${" in literal:
                        continue  # template literal with interpolation is not a literal secret
                    if not PLACEHOLDER_RE.search(literal):
                        errors.append(f"node {n!r}: code assigns a literal to {m.group('name')}")

    # ---- connections -------------------------------------------------------------
    incoming: dict[str, int] = {n: 0 for n in names}
    outgoing_ai: set[str] = set()
    for src, by_type in connections.items():
        if src not in names:
            errors.append(f"connection from unknown node {src!r}")
            continue
        if not isinstance(by_type, dict):
            errors.append(f"connections[{src!r}] must be an object")
            continue
        for conn_type, outputs in by_type.items():
            for output in outputs or []:
                for link in output or []:
                    target = link.get("node") if isinstance(link, dict) else None
                    if target not in names:
                        errors.append(f"{src!r} connects to unknown node {target!r}")
                        continue
                    if link.get("type") != conn_type:
                        errors.append(f"{src!r} -> {target!r}: connection type mismatch")
                    incoming[target] += 1
                    if conn_type.startswith("ai_"):
                        outgoing_ai.add(src)

    triggers = [n for n, node in names.items() if is_trigger(node)]
    if names and not triggers:
        errors.append("no trigger node found")
    for n, node in names.items():
        if node.get("type") == "n8n-nodes-base.stickyNote" or is_trigger(node) or n in outgoing_ai:
            continue
        if incoming[n] == 0:
            errors.append(f"node {n!r} has no incoming connection (orphaned)")
        if node.get("type") == "n8n-nodes-base.noOp":
            warnings.append(f"node {n!r} is a NoOp placeholder")

    return errors, warnings


def collect(args: list[str]) -> list[Path]:
    targets = [Path(a) for a in args] or [DEFAULT_DIR]
    files: list[Path] = []
    for t in targets:
        if t.is_dir():
            files.extend(sorted(t.rglob("*.json")))
        elif t.is_file():
            files.append(t)
        else:
            print(f"ERROR {t}: no such file or directory")
            sys.exit(2)
    return files


def main(argv: list[str]) -> int:
    files = collect(argv)
    if not files:
        print("No workflow files found.")
        return 1

    failed = 0
    for f in files:
        errors, warnings = check_workflow(f)
        try:
            label = f.resolve().relative_to(REPO_ROOT).as_posix()
        except ValueError:
            label = str(f)
        print(f"{'FAIL' if errors else 'PASS'}  {label}")
        for e in errors:
            print(f"      error:   {e}")
        for w in warnings:
            print(f"      warning: {w}")
        failed += bool(errors)

    print(f"\n{len(files) - failed}/{len(files)} workflow file(s) passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

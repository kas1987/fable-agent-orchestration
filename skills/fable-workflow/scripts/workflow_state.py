#!/usr/bin/env python3
"""Manage durable local state for a Fable coding workflow."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
ITEM_STATUSES = {
    "queued",
    "in_progress",
    "review",
    "blocked",
    "done",
    "refuted",
    "held",
}
TERMINAL_STATUSES = {"done", "refuted", "held"}
EVIDENCE_OUTCOMES = {"pass", "fail", "partial", "refuted"}
EVIDENCE_KINDS = {"command", "ci", "review", "diff", "runtime", "refutation"}
ALLOWED_TRANSITIONS = {
    "queued": {"in_progress", "blocked", "held", "refuted"},
    "in_progress": {"review", "blocked", "held", "refuted"},
    "review": {"in_progress", "blocked", "done", "held", "refuted"},
    "blocked": {"queued", "in_progress", "held", "refuted"},
    "held": {"queued", "in_progress"},
    "done": set(),
    "refuted": set(),
}


class StateError(ValueError):
    """Raised when workflow state violates its contract."""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise StateError(f"state file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateError(f"cannot read valid JSON state: {exc}") from exc
    if not isinstance(data, dict):
        raise StateError("workflow state must be a JSON object")
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = now_utc()
    payload = json.dumps(state, indent=2, sort_keys=True) + "\n"
    handle, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def item_by_id(state: dict[str, Any], item_id: str) -> dict[str, Any]:
    for item in state.get("items", []):
        if item.get("id") == item_id:
            return item
    raise StateError(f"unknown slice id: {item_id}")


def validate_state(state: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if state.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if not str(state.get("objective", "")).strip():
        errors.append("objective is required")
    if not str(state.get("base_branch", "")).strip():
        errors.append("base_branch is required")
    if state.get("status") not in {"active", "complete"}:
        errors.append("workflow status must be active or complete")
    items = state.get("items")
    if not isinstance(items, list):
        return errors + ["items must be an array"]

    seen: set[str] = set()
    for index, item in enumerate(items):
        prefix = f"items[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} must be an object")
            continue
        item_id = str(item.get("id", "")).strip()
        if not item_id:
            errors.append(f"{prefix}.id is required")
        elif item_id in seen:
            errors.append(f"duplicate slice id: {item_id}")
        seen.add(item_id)
        for field in ("summary", "invariant", "gate"):
            if not str(item.get(field, "")).strip():
                errors.append(f"{prefix}.{field} is required")
        status = item.get("status")
        if status not in ITEM_STATUSES:
            errors.append(f"{prefix}.status is invalid: {status}")
        if status in {"in_progress", "review"} and not str(item.get("worker", "")).strip():
            errors.append(f"{prefix}.worker is required for status {status}")
        evidence = item.get("evidence")
        if not isinstance(evidence, list):
            errors.append(f"{prefix}.evidence must be an array")
            continue
        for evidence_index, record in enumerate(evidence):
            eprefix = f"{prefix}.evidence[{evidence_index}]"
            if not isinstance(record, dict):
                errors.append(f"{eprefix} must be an object")
                continue
            if record.get("kind") not in EVIDENCE_KINDS:
                errors.append(f"{eprefix}.kind is invalid")
            if record.get("outcome") not in EVIDENCE_OUTCOMES:
                errors.append(f"{eprefix}.outcome is invalid")
            if not str(record.get("value", "")).strip():
                errors.append(f"{eprefix}.value is required")
        if status == "done" and not any(record.get("outcome") == "pass" for record in evidence):
            errors.append(f"{prefix} is done without passing evidence")
        if status == "refuted" and not any(record.get("outcome") == "refuted" for record in evidence):
            errors.append(f"{prefix} is refuted without refutation evidence")
        if status == "held" and not evidence:
            errors.append(f"{prefix} is held without evidence")

    if state.get("status") == "complete":
        open_items = [item.get("id", "<unknown>") for item in items if item.get("status") not in TERMINAL_STATUSES]
        if open_items:
            errors.append("complete workflow has open slices: " + ", ".join(open_items))
    return errors


def require_valid(state: dict[str, Any]) -> None:
    errors = validate_state(state)
    if errors:
        raise StateError("; ".join(errors))


def command_init(args: argparse.Namespace) -> dict[str, Any]:
    if args.state.exists():
        raise StateError(f"state file already exists: {args.state}")
    timestamp = now_utc()
    state = {
        "schema_version": SCHEMA_VERSION,
        "objective": args.objective.strip(),
        "base_branch": args.base_branch.strip(),
        "status": "active",
        "created_at": timestamp,
        "updated_at": timestamp,
        "items": [],
    }
    require_valid(state)
    save_state(args.state, state)
    return state


def command_add(args: argparse.Namespace) -> dict[str, Any]:
    state = load_state(args.state)
    require_valid(state)
    if state["status"] == "complete":
        raise StateError("cannot add a slice to a complete workflow")
    if any(item.get("id") == args.id for item in state["items"]):
        raise StateError(f"slice id already exists: {args.id}")
    state["items"].append(
        {
            "id": args.id.strip(),
            "summary": args.summary.strip(),
            "scope": args.scope.strip(),
            "invariant": args.invariant.strip(),
            "non_scope": args.non_scope.strip(),
            "gate": args.gate.strip(),
            "status": "queued",
            "worker": "",
            "branch": "",
            "worktree": "",
            "evidence": [],
        }
    )
    require_valid(state)
    save_state(args.state, state)
    return state


def command_assign(args: argparse.Namespace) -> dict[str, Any]:
    state = load_state(args.state)
    require_valid(state)
    item = item_by_id(state, args.id)
    if item["status"] not in {"queued", "blocked", "held"}:
        raise StateError(f"cannot assign slice from status {item['status']}")
    item.update(
        {
            "worker": args.worker.strip(),
            "branch": args.branch.strip(),
            "worktree": args.worktree.strip(),
            "status": "in_progress",
        }
    )
    require_valid(state)
    save_state(args.state, state)
    return state


def command_evidence(args: argparse.Namespace) -> dict[str, Any]:
    state = load_state(args.state)
    require_valid(state)
    if state["status"] == "complete":
        raise StateError("cannot add evidence to a complete workflow")
    item = item_by_id(state, args.id)
    record = {
        "kind": args.kind,
        "outcome": args.outcome,
        "value": args.value.strip(),
        "head": args.head.strip(),
        "recorded_at": now_utc(),
    }
    if not any(
        existing.get("kind") == record["kind"]
        and existing.get("outcome") == record["outcome"]
        and existing.get("value") == record["value"]
        and existing.get("head") == record["head"]
        for existing in item["evidence"]
    ):
        item["evidence"].append(record)
    require_valid(state)
    save_state(args.state, state)
    return state


def command_set_status(args: argparse.Namespace) -> dict[str, Any]:
    state = load_state(args.state)
    require_valid(state)
    if state["status"] == "complete":
        raise StateError("cannot change a slice in a complete workflow")
    item = item_by_id(state, args.id)
    previous = item["status"]
    if args.status == previous:
        return state
    if args.status not in ALLOWED_TRANSITIONS[previous]:
        raise StateError(f"invalid transition: {previous} -> {args.status}")
    item["status"] = args.status
    errors = validate_state(state)
    if errors:
        item["status"] = previous
        raise StateError("; ".join(errors))
    save_state(args.state, state)
    return state


def command_close(args: argparse.Namespace) -> dict[str, Any]:
    state = load_state(args.state)
    require_valid(state)
    if not state["items"]:
        raise StateError("cannot close a workflow with no slices")
    open_items = [item["id"] for item in state["items"] if item["status"] not in TERMINAL_STATUSES]
    if open_items:
        raise StateError("cannot close; open slices: " + ", ".join(open_items))
    state["status"] = "complete"
    require_valid(state)
    save_state(args.state, state)
    return state


def render_summary(state: dict[str, Any]) -> str:
    counts = {status: 0 for status in ITEM_STATUSES}
    for item in state.get("items", []):
        counts[item.get("status", "blocked")] += 1
    count_text = ", ".join(f"{status}={counts[status]}" for status in sorted(counts) if counts[status]) or "none"
    lines = [
        f"objective: {state.get('objective', '')}",
        f"workflow_status: {state.get('status', '')}",
        f"base_branch: {state.get('base_branch', '')}",
        f"slices: {count_text}",
    ]
    for item in state.get("items", []):
        lines.append(f"- {item['id']}: {item['status']} | {item['summary']} | evidence={len(item['evidence'])}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path(".fable/workflow.json"))
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", help="initialize a workflow")
    init.add_argument("--objective", required=True)
    init.add_argument("--base-branch", default="main")

    add = subparsers.add_parser("add", help="add a queued slice")
    add.add_argument("--id", required=True)
    add.add_argument("--summary", required=True)
    add.add_argument("--scope", default="")
    add.add_argument("--invariant", required=True)
    add.add_argument("--non-scope", default="")
    add.add_argument("--gate", required=True)

    assign = subparsers.add_parser("assign", help="assign a slice")
    assign.add_argument("--id", required=True)
    assign.add_argument("--worker", required=True)
    assign.add_argument("--branch", default="")
    assign.add_argument("--worktree", default="")

    evidence = subparsers.add_parser("evidence", help="record evidence")
    evidence.add_argument("--id", required=True)
    evidence.add_argument("--kind", choices=sorted(EVIDENCE_KINDS), required=True)
    evidence.add_argument("--outcome", choices=sorted(EVIDENCE_OUTCOMES), required=True)
    evidence.add_argument("--value", required=True)
    evidence.add_argument("--head", default="")

    set_status = subparsers.add_parser("set-status", help="set a slice status")
    set_status.add_argument("--id", required=True)
    set_status.add_argument("--status", choices=sorted(ITEM_STATUSES), required=True)

    subparsers.add_parser("check", help="validate workflow state")
    subparsers.add_parser("summary", help="print workflow summary")
    subparsers.add_parser("close", help="close a terminal workflow")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            state = command_init(args)
        elif args.command == "add":
            state = command_add(args)
        elif args.command == "assign":
            state = command_assign(args)
        elif args.command == "evidence":
            state = command_evidence(args)
        elif args.command == "set-status":
            state = command_set_status(args)
        elif args.command == "close":
            state = command_close(args)
        else:
            state = load_state(args.state)
            require_valid(state)

        if args.command == "summary":
            print(render_summary(state))
        elif args.command == "check":
            print("workflow state is valid")
        else:
            print(render_summary(state))
        return 0
    except StateError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

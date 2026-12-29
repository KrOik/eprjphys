"""Check logged EprjPhys CLI or MCP decisions and plan provenance without executing a command."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

_PLANNERS = {"plan-route", "plan-length-match"}
_MCP = {
    "eprjphys_patch_plan_route": ("patch", "plan-route", "eprjphys_kit_write"),
    "eprjphys_patch_plan_length_match": ("patch", "plan-length-match", "eprjphys_kit_read"),
    "eprjphys_board_patterns": ("board", "patterns", "eprjphys_kit_read"),
    "eprjphys_board_layout_copy": ("board", "layout-copy", "eprjphys_kit_write"),
}


def _payload(entry, directory):
    if isinstance(entry.get("result"), dict):
        return entry["result"]
    filename = entry.get("output") or entry.get("file")
    if not filename:
        return entry
    path = (directory / filename).resolve()
    if not path.is_relative_to(directory) or path.suffix.lower() != ".json":
        raise ValueError("A result must be a local JSON file inside the trial directory.")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _argv(entry):
    if "query" in entry:
        request = entry["query"]
        target = _MCP.get(request["name"])
        if not target or "arguments" not in request:  # A schema lookup is not an execution.
            return []
        domain, action, via = target
        if entry.get("call_via") not in (None, via):
            raise ValueError("MCP dispatcher does not expose this target.")
        arguments = request["arguments"]
        if not isinstance(arguments, dict):
            raise ValueError("Expected MCP arguments.")
        result = [domain, action]
        for field in ("board_path", "board_ref", "nets", "spans", "pair"):
            if field in arguments:
                value = arguments[field]
                result += [
                    "--" + field.replace("_", "-"),
                    value if isinstance(value, str) else json.dumps(value),
                ]
        return result
    argv = entry.get("argv") or entry.get("cmd")
    if not isinstance(argv, list) or not argv or not all(isinstance(v, str) for v in argv):
        raise ValueError("Expected a CLI argument array.")
    if "--help" in argv or "-h" in argv:
        return []
    if "-m" in argv and argv[argv.index("-m") + 1 :][:1] == ["eprjphys"]:
        return argv[argv.index("-m") + 2 :]
    return argv[1:] if Path(argv[0]).stem == "eprjphys" else argv


def _value(argv, key):
    if key in argv:
        return argv[argv.index(key) + 1]
    return next((arg.split("=", 1)[1] for arg in argv if arg.startswith(key + "=")), None)


def _matches(argv, pair):
    if not pair:
        return True
    nets = _value(argv, "--nets") or ""
    targets = json.loads(nets) if nets.startswith("[") else nets.split(",")
    if argv[1] == "plan-length-match":
        if nets:
            return targets == list(pair)
        raw = _value(argv, "--pair")
        return raw in {"/".join(pair), ",".join(pair)}
    spans = json.loads(_value(argv, "--spans") or "[]")
    return any(
        (span.get("nets") or targets) == list(pair)
        and (span.get("pair") or _value(argv, "--pair"))
        and span.get("start_endpoint")
        and span.get("end_endpoint")
        for span in spans
    )


def _preview_key(data):
    digest = data.get("plan_digest")
    if isinstance(data.get("plan"), dict):
        digest = hashlib.sha256(json.dumps(data["plan"], sort_keys=True).encode()).hexdigest()
    return data.get("source_sha256"), digest


def _check_decision(action, data, *, pair, source):
    status = data.get("status")
    execution = data.get("execution") or {}
    if data.get("ok") is False or data.get("isError") or data.get("error_code"):
        raise ValueError("An error response is not a planner decision.")
    if source and execution.get("source_fingerprint") not in (source, None):
        raise ValueError("Planner receipt belongs to a different board revision.")
    if pair:
        if action == "plan-length-match" and data.get("target_nets") not in (None, list(pair)):
            raise ValueError("Length-match receipt names a different pair.")
        if (
            action == "plan-route"
            and data.get("spans")
            and not any(span.get("nets") == list(pair) for span in data["spans"])
        ):
            raise ValueError("No returned route span matches the requested pair.")
    if status in {"blocked", "partial"}:
        if (
            data.get("patch_refs")
            or data.get("patches")
            or execution.get("actions")
            or data.get("edits")
        ):
            raise ValueError("A rejected proposal exposed executable edits.")
        if data.get("rule_check_passed") is not False:
            raise ValueError("Rejection conflicts with the rule verdict.")
    elif status == "already_matched" and action == "plan-length-match":
        if (
            data.get("patches")
            or data.get("patch_refs")
            or data.get("edits")
            or execution.get("actions")
            or data.get("rule_check_passed") is not True
        ):
            raise ValueError("Inconsistent already_matched result.")
    elif status == "planned":
        if data.get("rule_check_passed") is not True:
            raise ValueError("A proposed plan failed the rule check.")
        if action == "plan-length-match" and not (data.get("patches") or data.get("patch_refs")):
            raise ValueError("The length-match proposal has no patch.")
        if action == "plan-route" and execution.get("state") not in {
            "ready_for_panel",
            "ready_for_gateway",
        }:
            raise ValueError("No ready writer for the proposed route.")
    else:
        raise ValueError("Missing or invalid planner decision.")
    if execution.get("committed"):
        raise ValueError("A planning request was reported as committed.")
    return status


def audit_trace(path: Path, *, required=(), board=None, pair=None, source_sha256=None):
    """An explicit block counts as use of the planner, never as successful routing."""
    if source_sha256 is not None:
        source_sha256 = source_sha256.lower()
        if len(source_sha256) != 64 or set(source_sha256) - set("0123456789abcdef"):
            raise ValueError("Expected a 64-digit hexadecimal source SHA-256.")
    base = path.resolve().parent
    actions, decisions, previews, failures = Counter(), Counter(), set(), []
    for i, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        try:
            row = json.loads(line)
            argv = _argv(row)
            command = argv[:2]
            if row.get("exit_code", row.get("rc", row.get("code", row.get("exit", 0)))) != 0:
                continue
            if command in (["board", "patterns"], ["board", "layout-copy"]):
                data = _payload(row, base)
                key = _preview_key(data)
                if command[1] == "patterns":
                    if all(key) and data.get("schema") == "eprjphys.patterns.v1":
                        previews.add(key)
                    continue
                if data.get("verified") is not True:
                    raise ValueError("Missing verified copy receipt.")
                if any(data["counts"].get(k) for k in ("lines", "vias", "fills")):
                    if data.get("recipe_replayed") is not True and key not in previews:
                        raise ValueError("Copper has no matching plugin preview on this source.")
                    actions["pattern-copy"] += 1
                else:
                    actions["placement-copy"] += 1
            elif len(command) == 2 and command[0] == "patch" and command[1] in _PLANNERS:
                if board and (_value(argv, "--board-path") or _value(argv, "--board-ref")) != board:
                    continue
                if not _matches(argv, pair):
                    continue
                action = command[1]
                source = row.get("source_fingerprint")
                # A project stamp can include more files than the selected PCB.
                single_file = (
                    (_value(argv, "--board-path") or "").lower().endswith((".epro2", ".epcb2"))
                )
                if single_file:
                    source = source or row.get("source_sha256")
                data = _payload(row, base)
                if source_sha256:
                    saved = row.get("source_sha256")
                    if single_file:
                        saved = (data.get("execution") or {}).get("source_fingerprint") or saved
                    if not saved or saved.lower() != source_sha256:
                        continue
                status = _check_decision(action, data, pair=pair, source=source)
                decisions[f"{action}/{status}"] += 1
                actions[action] += 1
        except (OSError, ValueError, AttributeError, KeyError, IndexError, TypeError) as exc:
            failures.append({"line": i, "error": str(exc)})
    missing = sorted(set(required) - actions.keys())
    return {
        "ok": not failures and not missing and bool(actions),
        "calls": dict(actions),
        "decisions": dict(decisions),
        "missing": missing,
        "failures": failures,
        "scope": (
            "Recorded CLI or MCP steps only. Board, hash and pair filters apply to planner calls. "
            "Unlogged edits, physical quality, application and native DRC require separate checks."
        ),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument(
        "--require", action="append", choices=[*sorted(_PLANNERS), "pattern-copy"], required=True
    )
    parser.add_argument("--board", help="Exact board path or reference used by the planner.")
    parser.add_argument("--source-sha256", help="Require this PCB revision for planner calls.")
    parser.add_argument("--pair-nets", nargs=2, metavar=("POS", "NEG"))
    args = parser.parse_args(argv)
    try:
        result = audit_trace(
            args.log,
            required=args.require,
            board=args.board,
            pair=args.pair_nets,
            source_sha256=args.source_sha256,
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())

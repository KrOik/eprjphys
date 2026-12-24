"""Evidence ledger for final board handoff. Findings remain visible after review."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from eprjphys.solvers.native_audit import sha256

SCHEMA = "eprjphys.layout-gate.v1"
EXIT = {"pass": 0, "blocked": 1, "unchecked": 2, "review": 3}
_MECH_EVIDENCE_RE = re.compile(
    r"(?:clearance|gap|mechanical|courtyard|outline|envelope|distance|pitch|interference|"
    r"净距|间距|机械|轮廓|包络|干涉|间隙)",
    re.I,
)
_MM_VALUE_RE = re.compile(r"\d+(?:\.\d+)?\s*mm(?![A-Za-z0-9_])", re.I)


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def project_hashes(pcb, sheet):
    sources = {pcb, *(pcb.with_suffix(s) for s in (".kicad_pro", ".kicad_sch", ".kicad_dru"))}
    sources.add(pcb.parent / "fp-lib-table")
    if sheet:
        sources.add(pcb.parent / sheet)
    if any(p.is_symlink() for p in sources):
        raise ValueError("signoff inputs must be regular project files")
    return {p.name: sha256(p) for p in sorted(sources) if p.is_file()}


def physical_issues(assembly, loops):
    for check, data in (("assembly", assembly), ("copper_loops", loops)):
        for row in data["unknown"]:
            if check == "assembly" and isinstance(row, dict):
                fb = row.get("fallback")
                if isinstance(fb, dict) and fb.get("status") in {"review", "blocked"}:
                    yield check, fb["status"], row
                    continue
            yield check, "unchecked", row
        for row in data["findings"]:
            yield check, row["status"], row


def _power_issues(power):
    if not power or (
        not power["stages"]
        and not power["paths"]
        and power["unresolved"] == ["no paths evaluated; supply --path FROM TO AMPS"]
    ):
        yield "power_scope", "review", "No automatic power paths. Verify applicability."
        return
    for stage in power["stages"]:
        rating = stage.get("documented_rating_a")
        if rating and stage["design_a"] < rating:
            yield "rating_reduced", "blocked", stage
    for reason in power["unresolved"]:
        yield "power_coverage", "unchecked", reason
    for row in power["paths"]:
        if row["status"] == "pass":
            continue
        state = "blocked" if row["status"] == "fail" else "unchecked"
        # A width screen can be conservative for short flares and parallel
        # copper. A written waiver alone can never override a negative margin.
        heat = row.get("local_heating")
        if (
            row.get("reason")
            in {
                "insufficient continuous width; widen or verify parallel flow",
                "terminal flare: measure local pad exits separately",
            }
            and heat
            and heat["status"] == "review"
            and not row.get("assumptions")
            and heat["demand_a"] == row["demand_a"]
            and heat["rise_limit_c"] == power["rise_c"]
        ):
            state = "review"
        yield "ampacity", state, row


def _drc_issues(native):
    if "failure" in native:
        yield "native_drc", "unchecked", native["failure"]
        return
    if not native["fill_matches"]:
        yield "stale_fill", "unchecked", "Refill, save, reload and re-run the gate."
    if native["disagreement"]:
        yield "courtyard_disagreement", "unchecked", native["disagreement"]
    for mode in ("original", "strict"):
        observed = native[mode]
        if observed["errors"] or observed["unconnected"]:
            yield "drc/" + mode, "blocked", {k: observed[k] for k in ("errors", "unconnected")}
        critical = {"shorting_items", "clearance", "unconnected_items"} & set(observed["ignored"])
        if critical:
            yield "drc_ignored/" + mode, "unchecked", sorted(critical)
    notices = defaultdict(dict)
    for mode in ("original", "strict"):
        for row in native[mode]["violations"]:
            if row["severity"] != "error":
                key = row["severity"] + "/" + row["type"]
                notices[key][fingerprint(row)] = row
    for code, items in sorted(notices.items()):
        yield "drc/" + code, "review", sorted(items)


def _issues(result):
    yield from physical_issues(result["assembly"], result["copper_loops"])
    yield from _drc_issues(result["native_drc"])
    yield from _power_issues(result["ampacity"])
    for item in result["functional_findings"]:
        if not item.startswith("ampacity/"):
            # `route_limit/` covers both route_quality limits and blocking
            # `route_limit/diff_geometry/<rule_id>/<scope>` findings (non-waivable);
            # mild `diff_geometry/<rule_id>/<scope>` findings route to `review`.
            yield (
                "layout",
                "blocked"
                if item.startswith(
                    ("projection/", "critical_loop/", "route_limit/", "loop_limit/", "space_limit/")
                )
                else "review",
                item,
            )
    for item in result["functional_unknown"]:
        if item.startswith("ampacity/") or item in (result["ampacity"] or {}).get("unresolved", []):
            continue
        yield (
            "functional_coverage",
            "review" if item == "no_functional_endpoints" else "unchecked",
            item,
        )
    decision = result.get("comparison", {}).get("decision")
    selection = result.get("selection")
    losses = selection["candidates"][0]["lost_paths"] if selection else []
    if decision == "unsafe_regression" or losses:
        yield "current_regression", "blocked", losses or result["comparison"]["lost_paths"]
    elif selection and (selection["recommended_index"] != 0 or selection["status"] != "selected"):
        yield "candidate_selection", "review", selection
    if decision in {"review_tradeoff", "keep_baseline", "incomplete"}:
        yield (
            "comparison",
            "unchecked" if decision == "incomplete" else "review",
            result["comparison"],
        )


def _decisions(path: Path, gate):
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing or symlinked review manifest")
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(doc, dict) or doc.get("schema") != "eprjphys.review.v1":
        raise ValueError("invalid review schema")
    for key in ("board_sha256", "scope_sha256"):
        if doc.get(key) != gate[key]:
            raise ValueError("stale review: " + key)
    rows = doc.get("decisions")
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty review decisions")
    pending = {r["id"]: r for r in gate["issues"] if r["status"] == "review"}
    verified = []
    fields = ("id", "reviewer", "reason", "evidence", "evidence_sha256")
    for row in rows:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) and row[k].strip() for k in fields
        ):
            raise ValueError("missing reviewer, reason, ID or evidence")
        item = pending.pop(row["id"], None)
        if item is None:
            raise ValueError("duplicate, stale or non-reviewable decision: " + row["id"])
        evidence = path.parent / row["evidence"]
        if (
            evidence.name != row["evidence"]
            or evidence.suffix not in {".md", ".txt", ".json"}
            or evidence.is_symlink()
            or not evidence.is_file()
            or evidence.resolve() == path.resolve()
            or evidence.resolve().parent != path.resolve().parent
        ):
            raise ValueError("expected separate adjacent text evidence")
        raw = evidence.read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["evidence_sha256"]:
            raise ValueError("review evidence changed")
        text = raw.decode("utf-8-sig")
        if not all(token in text for token in (gate["board_sha256"], row["id"], row["reason"])):
            raise ValueError("evidence must identify the board, issue and decision rationale")
        if item["check"] == "ampacity":
            heat = item["detail"]["local_heating"]
            if (
                row.get("boundary") != heat["required_boundary"]
                or row["boundary"] not in text
                or str(heat["demand_a"]) not in text
                or str(heat["rise_limit_c"]) not in text
            ):
                raise ValueError("missing same-condition thermal boundary evidence")
        if item["check"] == "assembly" and isinstance(item["detail"], dict):
            detail = item["detail"]
            fb = detail.get("fallback")
            if isinstance(fb, dict):
                env = row.get("fallback_envelope")
                nearest_gap = fb.get("nearest_gap_mm")
                has_quant = bool(_MM_VALUE_RE.search(text)) or (
                    nearest_gap is not None and str(nearest_gap) in text
                )
                if (
                    not isinstance(env, str)
                    or not env.strip()
                    or env != fb.get("proxy_source")
                    or detail.get("ref", "") not in text
                    or detail.get("source", "") not in text
                    or env not in text
                    or not _MECH_EVIDENCE_RE.search(text)
                    or not has_quant
                ):
                    raise ValueError(
                        "missing fallback envelope or quantitative mechanical clearance evidence"
                    )
            elif detail.get("kind") == "fallback_courtyard":
                refs = detail.get("refs") or []
                if not all(r in text for r in refs) or not _MECH_EVIDENCE_RE.search(text):
                    raise ValueError(
                        "missing component references or mechanical clearance evidence"
                    )
        verified.append(
            {k: row[k] for k in (*fields, "boundary", "fallback_envelope") if k in row}
        )
    return verified


def evaluate(result, inputs, *, resolutions=None):
    scope = dict(
        inputs=inputs,
        conditions=result["conditions"],
        schema=SCHEMA,
        clearances=result["assembly"].get("required_gaps_mm"),
    )
    gate = dict(
        schema=SCHEMA,
        board_sha256=result["board_sha256"],
        scope_sha256=fingerprint(scope),
        inputs=inputs,
        issues=[],
        accepted=[],
    )
    seen = set()
    for name, state, detail in _issues(result):
        issue_id = name + "/" + fingerprint([state, detail])[:16]
        if issue_id in seen:
            continue
        seen.add(issue_id)
        gate["issues"].append(dict(id=issue_id, check=name, status=state, detail=detail))
    if resolutions:
        try:
            gate["accepted"] = _decisions(resolutions, gate)
            gate["manifest_sha256"] = sha256(resolutions)
        except (OSError, ValueError) as exc:
            gate["issues"].append(
                dict(
                    id="review_manifest",
                    check="review_manifest",
                    status="unchecked",
                    detail=str(exc),
                )
            )
    resolved = {d["id"] for d in gate["accepted"]}
    remaining = [i for i in gate["issues"] if i["id"] not in resolved]
    states = {row["status"] for row in remaining}
    gate["pending"] = [row["id"] for row in remaining]
    gate["status"] = next((s for s in ("blocked", "unchecked", "review") if s in states), "pass")
    gate["exit_code"] = EXIT[gate["status"]]
    gate["conditional"] = bool(resolved)
    gate["scope"] = (
        "Saved-board handoff only. Review evidence needs independent verification. "
        "Does not certify thermal limits, assembly tolerances or official scoring."
    )
    return gate

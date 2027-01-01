"""HTTP mixin for geometry, 3D collision, assertions, and electrical gates."""

from __future__ import annotations

import base64
import contextlib
import json
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eprjphys.adapters.jlc_schematic import extract_schematic_layout_snapshot
from eprjphys.adapters.lceda_cli import LcedaCliClient
from eprjphys.adapters.obj_mesh_loader import (
    ObjMeshExportRequiredError,
    resolve_obj_mesh_snapshot,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import sanitize_error_text
from eprjphys.core.schematic_ir import BBox, Component3DAnchor
from eprjphys.core.telemetry import bucket_count
from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.core.watermark import maybe_seal_structured_dict
from eprjphys.orchestration import project_cache
from eprjphys.services.gate_service import (
    apply_standalone_gate_waivers,
    run_collision_gate,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled

from .cache import CachedBoardEntry
from .common import BridgeValidationError, _vcs_opt_dict, _vcs_opt_str, _vcs_resolve_path
from .context import DomainController

if TYPE_CHECKING:
    from .server import BridgeServer


def audit_collision_3d(*args, **kwargs):
    from eprjphys.solvers.collision_3d import audit_collision_3d as run
    return run(*args, **kwargs)


def run_copper_dfm(*args, **kwargs):
    from eprjphys.solvers.copper_dfm import run_copper_dfm as run
    return run(*args, **kwargs)


def run_declarative_assertions(*args, **kwargs):
    from eprjphys.solvers.declarative_assertions import run_declarative_assertions as run
    return run(*args, **kwargs)


def run_electrical_audit(*args, **kwargs):
    from eprjphys.solvers.electrical_audit import run_electrical_audit as run
    return run(*args, **kwargs)


def run_padcheck(*args, **kwargs):
    from eprjphys.solvers.padcheck_2d import run_padcheck as run
    return run(*args, **kwargs)


class GateController(DomainController):
    """Domain controller for geometry, 3D collision, assertions, and electrical gates."""

    if TYPE_CHECKING:
        server: BridgeServer

    def _seal_gate_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return maybe_seal_structured_dict(
            payload,
            surface="ext_ui",
            build_stamp=self.server.build_info.get("build_stamp", ""),
        )

    @staticmethod
    def _slice_gate_findings(
        payload: dict[str, Any], data: Mapping[str, Any]
    ) -> dict[str, Any]:
        findings = payload.get("findings")
        if not isinstance(findings, list):
            return payload
        summary_only = bool(data.get("summary_only", False))
        raw_limit = data.get("max_findings", data.get("findings_limit"))
        raw_offset = data.get("findings_offset", 0)
        if not summary_only and raw_limit is None and not raw_offset:
            return payload
        total = len(findings)
        offset = max(0, int(raw_offset or 0))
        if summary_only:
            limit = 0
        elif raw_limit is not None:
            limit = max(0, int(raw_limit))
        else:
            limit = max(0, total - offset)
        sliced = findings[offset : offset + limit]
        out = dict(payload)
        out["findings"] = sliced
        out["findings_slice"] = {
            "total": total,
            "offset": offset,
            "limit": limit,
            "returned": len(sliced),
            "truncated": (offset + len(sliced)) < total,
        }
        return out

    @staticmethod
    def _parse_pcb_index(data: Mapping[str, Any]) -> int | None:
        raw = data.get("pcb_index")
        if raw is None:
            return None
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
            raise BridgeValidationError(
                "Invalid 'pcb_index': expected a positive integer (>= 1)."
            )
        return raw

    def _resolve_gate_board(
        self,
        data: Mapping[str, Any],
        *,
        required: bool = True,
    ) -> tuple[
        BoardGeometry | None,
        Path | None,
        str | None,
        CachedBoardEntry | None,
        dict[str, Any],
    ]:
        pcb_index = self._parse_pcb_index(data)
        repo_root = _vcs_opt_str(data, "repo_root")
        base_root = Path(repo_root).resolve() if repo_root else None

        token_raw = _vcs_opt_str(data, "board_token")
        board_ref = _vcs_opt_str(data, "board_ref")
        if not token_raw and board_ref and self.server.board_cache.get(board_ref) is not None:
            token_raw = board_ref

        if token_raw:
            if pcb_index is not None:
                raise BridgeValidationError(
                    "Cannot specify 'pcb_index' together with 'board_token'."
                )
            entry = self.ctx.board._require_cached_entry(token_raw)
            _, fb_board = self.ctx.vcs._resolve_board_token_fallback({"board_token": token_raw})
            resolved_p = Path(fb_board) if fb_board and Path(fb_board).exists() else None
            return entry.board, resolved_p, entry.board_token, entry, {}

        board_path_raw = _vcs_opt_str(data, "board_path")
        project_path_raw = _vcs_opt_str(data, "project_path")
        if board_path_raw:
            raw_path, path_field = board_path_raw, "board_path"
        elif project_path_raw:
            raw_path, path_field = project_path_raw, "project_path"
        elif board_ref:
            raw_path, path_field = board_ref, "board_ref"
        else:
            raw_path, path_field = None, "board_path"
        if not raw_path:
            if required:
                raise BridgeValidationError(
                    "Missing required 'board_token', 'board_path', or 'project_path'."
                )
            return None, None, None, None, {}

        board_p = _vcs_resolve_path(
            raw_path,
            base_root,
            field_name=path_field,
            reject_protected_metadata=True,
        )
        if not board_p.exists():
            raise BridgeValidationError(
                f"Board or project path does not exist: {sanitize_error_text(raw_path)}"
            )
        selected = project_cache.read_project(board_p, pcb_index)
        selected.require_single()
        board = selected.board
        return board, board_p, None, None, dict(selected.scope)

    @staticmethod
    def _resolve_gate_design(
        data: Mapping[str, Any], *, base_root: Path | None = None
    ) -> dict[str, Any] | None:
        raw_design = data.get("design")
        if isinstance(raw_design, Mapping):
            return dict(raw_design)
        design_path_raw = _vcs_opt_str(data, "design_path")
        if not design_path_raw:
            return None
        design_p = _vcs_resolve_path(
            design_path_raw,
            base_root,
            field_name="design_path",
            require_root=True,
            reject_protected_metadata=True,
        )
        if not design_p.is_file():
            raise BridgeValidationError(
                f"Design JSON file does not exist: {sanitize_error_text(design_path_raw)}"
            )
        parsed = json.loads(design_p.read_text(encoding="utf-8"))
        if not isinstance(parsed, Mapping):
            raise BridgeValidationError("Design JSON root must be an object.")
        return dict(parsed)

    @staticmethod
    def _parse_eda_component_anchors(raw_components: Sequence[Any]) -> list[Component3DAnchor]:
        anchors: list[Component3DAnchor] = []
        for item in raw_components:
            if not isinstance(item, Mapping):
                continue
            refdes = str(item.get("refdes") or item.get("designator") or "").strip()
            if not refdes:
                continue
            layer = str(item.get("layer") or item.get("side") or "top")
            x_mm = float(item.get("x_mm", item.get("x", 0.0)) or 0.0)
            y_mm = float(item.get("y_mm", item.get("y", 0.0)) or 0.0)
            angle_deg = float(item.get("angle_deg", item.get("rotation", 0.0)) or 0.0)
            model_uuid = str(
                item.get("model_uuid")
                or item.get("model_3d_uuid")
                or item.get("model3dUuid")
                or ""
            ).strip()
            model_title = str(
                item.get("model_title")
                or item.get("model_3d_title")
                or item.get("model3dTitle")
                or ""
            ).strip()
            exported = bool(item.get("exported", True))
            raw_pads = item.get("pad_boxes_mm") or item.get("padBoxes") or item.get("pads") or ()
            pad_boxes: list[BBox] = []
            if isinstance(raw_pads, Sequence) and not isinstance(raw_pads, (str, bytes)):
                for pad in raw_pads:
                    if isinstance(pad, Sequence) and not isinstance(pad, (str, bytes)):
                        if len(pad) >= 4:
                            pad_boxes.append(
                                (float(pad[0]), float(pad[1]), float(pad[2]), float(pad[3]))
                            )
                    elif isinstance(pad, Mapping):
                        if all(k in pad for k in ("min_x", "min_y", "max_x", "max_y")):
                            pad_boxes.append(
                                (
                                    float(pad["min_x"]),
                                    float(pad["min_y"]),
                                    float(pad["max_x"]),
                                    float(pad["max_y"]),
                                )
                            )
                        else:
                            px = float(pad.get("x_mm", pad.get("x", x_mm)) or 0.0)
                            py = float(pad.get("y_mm", pad.get("y", y_mm)) or 0.0)
                            pw = abs(float(pad.get("width_mm", pad.get("width", 0.0)) or 0.0))
                            ph = abs(float(pad.get("height_mm", pad.get("height", 0.0)) or 0.0))
                            pad_boxes.append(
                                (px - 0.5 * pw, py - 0.5 * ph, px + 0.5 * pw, py + 0.5 * ph)
                            )
            anchors.append(
                Component3DAnchor(
                    refdes=refdes,
                    layer=layer,
                    x_mm=x_mm,
                    y_mm=y_mm,
                    angle_deg=angle_deg,
                    pad_boxes_mm=tuple(pad_boxes),
                    model_uuid=model_uuid,
                    model_title=model_title,
                    exported=exported,
                )
            )
        return anchors

    def _dispatch_gate_check(
        self, path: str, body: bytes
    ) -> tuple[str, dict[str, Any] | None, dict[str, Any], str | None]:
        data = self._decode_json_object(body)
        if path in {"/api/v1/gate/padcheck", "/api/v1/gate/dfm"}:
            gate = path.rsplit("/", 1)[1]
            with self._maybe_enforce_session_routing(data):
                payload = self._geometry_gate(gate, data)
            self._send_json(HTTPStatus.OK, payload)
            total = payload.get("findings_slice", {}).get("total", len(payload.get("findings", [])))
            props = dict(
                gate=gate,
                strict=bool(data.get("strict", False)),
                passed=payload["passed"],
                findings_bucket=bucket_count(total),
            )
            return "completed", {"ok": True, **props}, props, None
        if path == "/api/v1/gate/collision":
            return self._handle_gate_collision(data)
        if path == "/api/v1/gate/assertions":
            return self._handle_gate_assertions(data)
        if path == "/api/v1/gate/electrical":
            return self._handle_gate_electrical(data)
        raise BridgeValidationError(f"Unknown gate endpoint: {path}")

    def _geometry_gate(self, gate, data, job=None):
        if job:
            job.start("gate_model")
        board, board_p, token, _, scope = self._resolve_gate_board(data, required=True)
        repo_root = _vcs_opt_str(data, "repo_root")
        base_root = (
            Path(repo_root).resolve() if repo_root else (board_p.parent if board_p else None)
        )
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        manifest_p = (
            _vcs_resolve_path(
                manifest_path_raw,
                base_root,
                field_name="manifest_path",
                require_root=True,
                reject_protected_metadata=True,
            )
            if manifest_path_raw
            else None
        )
        strict = bool(data.get("strict", False))
        rules = _vcs_opt_dict(data, "rules")
        if job:
            job.check()
        if gate == "padcheck":
            min_score = None
            result = run_padcheck(board, strict=strict, rules=rules)
        else:
            design = self._resolve_gate_design(data, base_root=base_root)
            rules = rules or _vcs_opt_dict(data, "dfm_rules")
            min_score = int(data["min_score"]) if data.get("min_score") is not None else None
            result = run_copper_dfm(board, rules=rules, design=design, strict=strict)
            if min_score is not None:
                summary = dict(result.get("summary") or {})
                score = int(summary.get("score", 100))
                summary.update(min_score=min_score, score_passed=score >= min_score)
                result = {**result, "summary": summary}
                if score < min_score:
                    result.update(ok=False, verdict="fail")
        if job:
            job.check()
        result = apply_standalone_gate_waivers(
            gate,
            result,
            manifest_path=manifest_p,
            repo_root=repo_root,
            board_path=board_p,
            min_score=min_score,
        )
        raw = {**result, **scope, "ok": True, "passed": bool(result.get("ok", False))}
        if board is not None:
            raw["board_name"] = board.name
        if token:
            raw["board_token"] = token
        if data.get("paged") is True and not data.get("summary_only"):
            rows = result.get("findings", [])
            size = 100
            if len(rows) > size:
                key = self.server.result_pages.save(
                    vault_key_fingerprint(),
                    token,
                    gate,
                    (rows[i : i + size] for i in range(0, len(rows), size)),
                    session=self._request_session_id(),
                )
                if key:
                    raw.update(page_id=key, page_size=size)
                    data = dict(data, max_findings=size, findings_offset=0)
        return self._seal_gate_payload(self._slice_gate_findings(raw, data))

    def _handle_gate_collision(
        self, data: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any] | None, dict[str, Any], str | None]:
        check_solver_cancelled()
        strict = bool(data.get("strict", False))
        refresh_3d = bool(data.get("refresh_3d", False))
        use_cli_export = bool(data.get("use_cli_export", refresh_3d))
        pcb_title = _vcs_opt_str(data, "pcb_title")

        obj_bytes: bytes | None = None
        raw_b64 = _vcs_opt_str(data, "obj_zip_base64") or _vcs_opt_str(data, "obj_base64")
        if raw_b64:
            if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            obj_bytes = base64.b64decode("".join(raw_b64.split()), validate=True)
        else:
            raw_text = data.get("obj_text")
            if isinstance(raw_text, str) and raw_text.strip():
                obj_bytes = raw_text.encode("utf-8")

        raw_eda_comps = data.get("eda_components")
        has_inline_anchors = isinstance(raw_eda_comps, Sequence) and not isinstance(
            raw_eda_comps, (str, bytes)
        )
        need_board = (
            obj_bytes is None
            and not has_inline_anchors
            and not _vcs_opt_str(data, "obj_path")
        )
        board, board_p, token, _, scope = self._resolve_gate_board(data, required=need_board)
        effective_pcb_title = pcb_title or (
            board.name if board is not None and board.name else None
        )

        repo_root = _vcs_opt_str(data, "repo_root")
        base_root = (
            Path(repo_root).resolve() if repo_root else (board_p.parent if board_p else None)
        )
        obj_path_raw = _vcs_opt_str(data, "obj_path")
        obj_path = (
            _vcs_resolve_path(
                obj_path_raw,
                base_root,
                field_name="obj_path",
                require_root=True,
                reject_protected_metadata=True,
            )
            if obj_path_raw
            else None
        )

        project_path_raw = _vcs_opt_str(data, "project_path") or _vcs_opt_str(data, "board_path")
        project_path = (
            _vcs_resolve_path(
                project_path_raw,
                base_root,
                field_name="project_path",
                require_root=True,
                reject_protected_metadata=True,
            )
            if project_path_raw
            else board_p
        )
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        manifest_p = (
            _vcs_resolve_path(
                manifest_path_raw,
                base_root,
                field_name="manifest_path",
                require_root=True,
                reject_protected_metadata=True,
            )
            if manifest_path_raw
            else None
        )

        exported_components: list[Any] = []

        def _cli_exporter(proj: Path) -> Path:
            root_dir = proj.parent if proj.is_file() else proj
            out_obj = root_dir / ".tmp" / "audit3d" / "board.obj"
            client = LcedaCliClient()
            exp_res = client.export_3d_component_obj(proj, effective_pcb_title, out_obj)
            comps = exp_res.get("components")
            if isinstance(comps, list):
                exported_components.extend(comps)
            return out_obj

        try:
            mesh = resolve_obj_mesh_snapshot(
                obj_bytes=obj_bytes,
                obj_path=obj_path,
                project_path=project_path,
                refresh_3d=refresh_3d,
                exporter=_cli_exporter if (use_cli_export and project_path is not None) else None,
            )
        except ObjMeshExportRequiredError as exc:
            err_payload = {
                "ok": False,
                "error_code": "OBJ_EXPORT_REQUIRED",
                "message": sanitize_error_text(str(exc), max_chars=400),
            }
            self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, err_payload)
            tprops = {"gate": "collision", "strict": strict, "verdict_status": "export_required"}
            return "failed", err_payload, tprops, "OBJ_EXPORT_REQUIRED"

        check_solver_cancelled()
        anchors: list[Component3DAnchor] | None = None
        if has_inline_anchors:
            anchors = self._parse_eda_component_anchors(raw_eda_comps)
        elif exported_components:
            anchors = self._parse_eda_component_anchors(exported_components)

        with self._maybe_enforce_session_routing(data):
            raw_payload = run_collision_gate(
                mesh,
                board=board,
                anchors=anchors,
                strict=strict,
                manifest_path=manifest_p,
                repo_root=repo_root or base_root,
                board_path=board_p or project_path or obj_path,
                extra_fields={
                    "ok": True,
                    "mesh_source": mesh.source,
                    "vertex_count": mesh.vertex_count,
                    "face_count": mesh.face_count,
                },
                solver=audit_collision_3d,
            )

        check_solver_cancelled()
        if scope:
            raw_payload.update(scope)
        if board is not None:
            raw_payload["board_name"] = board.name
        if token:
            raw_payload["board_token"] = token
        payload = self._seal_gate_payload(self._slice_gate_findings(raw_payload, data))
        self._send_json(HTTPStatus.OK, payload)
        tprops = {
            "gate": "collision",
            "strict": strict,
            "verdict_status": raw_payload["verdict_status"],
            "passed": raw_payload["passed"],
            "solids_bucket": bucket_count(int(raw_payload.get("solids_count", 0))),
            "findings_bucket": bucket_count(len(raw_payload.get("findings", []))),
        }
        return "completed", {"ok": True, **tprops}, tprops, None

    def _handle_gate_assertions(
        self, data: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any], dict[str, Any], str | None]:
        board, board_p, token, entry, scope = self._resolve_gate_board(data, required=False)
        repo_root = _vcs_opt_str(data, "repo_root")
        base_root = (
            Path(repo_root).resolve() if repo_root else (board_p.parent if board_p else None)
        )
        design = self._resolve_gate_design(data, base_root=base_root)
        placement_review = _vcs_opt_dict(data, "placement_review")
        design_intent = _vcs_opt_dict(data, "design_intent")

        if board is None and design is None and placement_review is None and design_intent is None:
            raise BridgeValidationError(
                "Provide at least one of 'board_token', 'board_path', 'design', "
                "'design_path', 'placement_review', or 'design_intent'."
            )

        schematic = None
        if board_p is not None and board_p.exists():
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(board_p)
        elif entry is not None and entry._sealed_raw:
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(
                    entry.raw_bytes, filename=entry.filename
                )

        with self._maybe_enforce_session_routing(data):
            result = run_declarative_assertions(
                board=board,
                design=design,
                placement_review=placement_review,
                design_intent=design_intent,
                schematic=schematic,
            )
        raw_payload: dict[str, Any] = {"ok": True, **result.to_dict(), **scope}
        if board is not None:
            raw_payload["board_name"] = board.name
        if token:
            raw_payload["board_token"] = token
        payload = self._seal_gate_payload(self._slice_gate_findings(raw_payload, data))
        self._send_json(HTTPStatus.OK, payload)
        tprops = {
            "gate": "assertions",
            "passed": result.passed,
            "findings_bucket": bucket_count(len(result.findings)),
            "skipped_bucket": bucket_count(len(result.skipped)),
        }
        return "completed", {"ok": True, **tprops}, tprops, None

    def _handle_gate_electrical(
        self, data: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any], dict[str, Any], str | None]:
        board, board_p, token, entry, scope = self._resolve_gate_board(data, required=False)
        repo_root = _vcs_opt_str(data, "repo_root")
        base_root = (
            Path(repo_root).resolve() if repo_root else (board_p.parent if board_p else None)
        )
        design = self._resolve_gate_design(data, base_root=base_root)

        schematic = None
        sch_path_raw = (
            _vcs_opt_str(data, "schematic_path")
            or _vcs_opt_str(data, "project_path")
            or _vcs_opt_str(data, "board_path")
        )
        if sch_path_raw:
            sch_p = _vcs_resolve_path(
                sch_path_raw,
                base_root,
                field_name="schematic_path",
                require_root=True,
                reject_protected_metadata=True,
            )
            if sch_p.exists():
                with contextlib.suppress(Exception):
                    schematic = extract_schematic_layout_snapshot(sch_p)
        elif board_p is not None and board_p.exists():
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(board_p)
        elif entry is not None and entry._sealed_raw:
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(
                    entry.raw_bytes, filename=entry.filename
                )

        if schematic is None and board is None and design is None:
            raise BridgeValidationError(
                "Provide at least one of 'board_token', 'board_path', 'project_path', "
                "'schematic_path', 'design', or 'design_path'."
            )

        min_score_raw = data.get("min_layout_score", data.get("min_score", 0))
        min_layout_score = int(min_score_raw or 0)
        include_audit_bundle = bool(data.get("include_audit_bundle", True))

        with self._maybe_enforce_session_routing(data):
            result = run_electrical_audit(
                schematic=schematic,
                board=board,
                design=design,
                min_layout_score=min_layout_score,
                include_audit_bundle=include_audit_bundle,
            )
        res_dict = result.to_dict()
        raw_payload: dict[str, Any] = {"ok": True, **res_dict, **scope}
        if board is not None:
            raw_payload["board_name"] = board.name
        if token:
            raw_payload["board_token"] = token
        payload = self._seal_gate_payload(raw_payload)
        self._send_json(HTTPStatus.OK, payload)
        summary = res_dict.get("summary") or {}
        tprops = {
            "gate": "electrical",
            "passed": result.passed,
            "include_audit_bundle": include_audit_bundle,
            "errors_bucket": bucket_count(summary.get("errors", 0)),
            "warnings_bucket": bucket_count(summary.get("warnings", 0)),
        }
        return "completed", {"ok": True, **tprops}, tprops, None


_GateHandlersMixin = GateController

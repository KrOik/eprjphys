"""Short, immutable continuations for read-only project directories."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.project_cache import Project, read_project

# Separate from board/patch references so exploring pages cannot evict edit state.
_MAX_QUERY_BYTES = 16 * 1024
_UNSAFE_TO_REPEAT = {"out_path", "target_document_uuid", "target_client_id"}
SUPPORTED = frozenset(
    {
        "eprjphys_board_neighborhood",
        "eprjphys_board_pinout",
        "eprjphys_board_topology",
    }
)
PAGE_REF = {
    "type": "string",
    "minLength": 1,
    "description": "Continue the same query with page_ref and offset=page.next_offset only.",
}
COLUMNS = {
    "type": "array",
    "items": {"type": "string", "minLength": 1},
    "minItems": 1,
    "description": "Return only these named columns in order, using a directory view.",
}


class PageReferences:
    def __init__(self, *, capacity=128):
        self._store = HandleStore(max_entries=capacity)

    def clear(self):
        self._store.clear()

    @staticmethod
    def continuation(result: dict) -> dict:
        """Keep row units and scope but do not retransmit the full project census."""
        if "page" not in result:
            return result
        reply = dict(result)
        reply.pop("summary", None)
        reply.pop("feature_counts", None)
        reply.pop("omitted_board_features", None)
        digest = reply.get("project_digest")
        if digest:
            reply["project_digest"] = {
                key: digest[key]
                for key in ("project_name", "source_kind", "pcb_index", "pin_scope")
                if key in digest
            }
        return reply

    def attach(self, name: str, args: dict, project: Project, result: dict) -> dict:
        page = result.get("page") or result.get("page_info")
        if (
            name not in SUPPORTED
            or not page
            or _UNSAFE_TO_REPEAT.intersection(args)
            or (
                page.get("next_offset") is None
                and not page.get("clipped_text")
                and not result.get("clipped_fields")
            )
        ):
            return result
        # A token names the same selection on every page. There is no mutable
        # cursor: replays and concurrent reads use explicit absolute offsets.
        # A one-board project accepts pcb_index=1 and resolves to the same
        # snapshot as its unqualified path or board_ref. Keep only the resolved
        # scope so switching to the handle does not churn the continuation.
        selection = {
            k: v
            for k, v in args.items()
            if k not in {"board_ref", "pcb_index", "offset", "page_ref"}
        }
        selection["board_path"] = str(project.path)
        selection.update(project.scope)
        if name == "eprjphys_board_neighborhood" and "limit" in selection:
            selection["page_size"] = selection.pop("limit")
        if selection.get("response_detail") == "compact":
            selection.pop("response_detail")
        if result.get("view"):
            selection["view"] = result["view"]
        if len(json.dumps(selection, ensure_ascii=False).encode()) > _MAX_QUERY_BYTES:
            result["page_ref_omitted"] = True
            return result
        token = self._store.register(
            {"tool": name, "source": project.stamp.hex(), "query": selection},
            prefix="q",
            payload=selection,
            metadata={
                "tool": name,
                "stamp": project.stamp,
                "board_ref": result.get("board_ref"),
            },
        )
        result["page_ref"] = token
        return result

    def expand(self, name: str, args: dict) -> dict:
        token = args["page_ref"]
        if not isinstance(token, str):
            raise HandleStoreError("HANDLE_NOT_FOUND", "Provide a valid page_ref.")
        record = self._store.resolve(token, expected_prefix="q")
        if record.metadata["tool"] != name:
            raise HandleStoreError(
                "HANDLE_CONFLICT",
                "Use page_ref on its original tool.",
                handle=token,
                details={"reason": "different_page_tool"},
            )
        selection = record.payload
        board_rows = name == "eprjphys_board_neighborhood"
        allowed = {"page_ref", "offset", "limit", "response_detail"}
        if board_rows:
            allowed.add("page_size")
        # Some clients replay columns, view or a board_ref on every call.
        # Only accept exact echoes of the selection that produced this page.
        # Never let an echo add parameters, rebind a path or replace a filter.
        echoed = args.keys() - allowed
        if (
            "board_ref" in echoed
            and args["board_ref"]
            and (args["board_ref"] == record.metadata["board_ref"])
        ):
            echoed.remove("board_ref")
        if args.get("offset") is None or any(
            key == "board_path"
            or key not in selection
            or json.dumps(args[key]) != json.dumps(selection[key])
            for key in echoed
        ):
            raise HandleStoreError(
                "HANDLE_CONFLICT",
                "Resume with page_ref and offset. Start a new query to change filters.",
                handle=token,
                details={"reason": "page_selection_conflict"},
            )
        if "limit" in args and "page_size" in args:
            raise HandleStoreError(
                "HANDLE_CONFLICT", "Use either limit or page_size.", handle=token
            )
        if board_rows and args.keys() & {"page_size", "limit"}:
            selection.pop("limit", None)
            selection.pop("page_size", None)
        selection.update({k: v for k, v in args.items() if k in allowed and k != "page_ref"})
        return selection

    def verify(self, token: str) -> Project:
        # The JSON-RPC preflight checks the filters. Read the actual source only
        # once, during dispatch, and execute on exactly this verified project.
        record = self._store.resolve(token, expected_prefix="q")
        selection = record.payload
        try:
            project = read_project(Path(selection["board_path"]), selection.get("pcb_index"))
        except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
            raise HandleStoreError(
                "HANDLE_CONFLICT",
                "Cannot reload this saved project. Start again with board_path.",
                handle=token,
                details={"reason": "stale_page_snapshot"},
            ) from exc
        if project.stamp != record.metadata["stamp"]:
            raise HandleStoreError(
                "HANDLE_CONFLICT",
                "Project changed during pagination. Start again with board_path.",
                handle=token,
                details={"reason": "stale_page_snapshot"},
            )
        return project

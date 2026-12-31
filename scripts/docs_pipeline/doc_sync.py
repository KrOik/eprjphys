"""Managed Markdown media region updater and review diff emitter."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from . import PipelinePaths, inventory, verifier
from .schema import ManifestFile, SceneSpec, StepSpec, load_manifest_file

_MANAGED_MARKER_RE = re.compile(
    r"(<!--\s*docs-media:begin\s+id=([\"'])([^\"']+)\2\s*-->)(.*?)(<!--\s*docs-media:end\s*-->)",
    re.DOTALL,
)
_REAL_SOLVER_CLAIMS_RE = re.compile(
    r"(?:real_solver|实算|真实求解|真实\s*EDA|jlc_eda_pro)",
    re.IGNORECASE,
)

_EXCLUDED_DIR_NAMES = frozenset({".vitepress", "assets", "public", "node_modules"})
_EXCLUDED_FILENAMES = frozenset({"README.md", "WRITING_GUIDE.md", "_template.md"})


def _is_editable_chapter_doc(md_path: Path, guide_root: Path) -> bool:
    """Allow edits ONLY on ``docs/guide/<chapter>/*.md`` (excluding root policy & template docs)."""
    try:
        rel = md_path.resolve().relative_to(guide_root.resolve())
    except ValueError:
        return False
    if len(rel.parts) != 2:
        return False
    chapter_dir, filename = rel.parts
    if chapter_dir in _EXCLUDED_DIR_NAMES or filename in _EXCLUDED_FILENAMES:
        return False
    return filename.endswith(".md")


def _rel_posix(from_dir: Path, to_file: Path) -> str:
    return Path(os.path.relpath(to_file.resolve(), from_dir.resolve())).as_posix()


def _escape_attr(value: str) -> str:
    return value.replace('"', "&quot;").replace("\n", " ").strip()


def _build_marker_index(
    scenes: list[SceneSpec],
) -> tuple[dict[str, tuple[SceneSpec, StepSpec]], dict[str, SceneSpec]]:
    step_index: dict[str, tuple[SceneSpec, StepSpec]] = {}
    video_index: dict[str, SceneSpec] = {}
    for scene in scenes:
        capture_steps = [s for s in scene.steps if s.output]
        for step in capture_steps:
            if step.name:
                step_index[f"{scene.id}:{step.name}"] = (scene, step)
        if len(capture_steps) == 1 and scene.id not in step_index:
            step_index[scene.id] = (scene, capture_steps[0])
        if scene.video and scene.video.enabled:
            video_index[scene.video.id] = scene
            if scene.id not in step_index and scene.id not in video_index:
                video_index[scene.id] = scene
    return step_index, video_index


def _render_managed_payload(
    marker_id: str,
    md_path: Path,
    paths: PipelinePaths,
    step_index: dict[str, tuple[SceneSpec, StepSpec]],
    video_index: dict[str, SceneSpec],
    manifest: ManifestFile | None,
) -> tuple[str | None, str | None, str | None]:
    """Return ``(rendered_body, skip_reason, error_message)`` for a marker."""
    if marker_id in step_index:
        scene, step = step_index[marker_id]
        assert step.output is not None
        if manifest and (entry := manifest.entries.get(step.output)) and entry.protected:
            return None, f"protected asset in manifest: {step.output}", None
        alt = (step.alt or scene.title).strip()
        if len(alt) < 4:
            return None, None, f"Marker {marker_id!r} alt text too short (< 4 chars): {alt!r}"
        if scene.tier == "tier1-fixture" and _REAL_SOLVER_CLAIMS_RE.search(alt):
            return (
                None,
                None,
                (
                    f"Marker {marker_id!r} (tier1-fixture) alt text cannot claim "
                    f"real solve/EDA: {alt!r}"
                ),
            )
        rel_asset = _rel_posix(md_path.parent, paths.repo_root / step.output)
        return f"![{alt}]({rel_asset})", None, None

    if marker_id in video_index:
        scene = video_index[marker_id]
        assert scene.video is not None
        video = scene.video
        primary_fmt = "webm" if "webm" in video.formats else video.formats[0]
        primary_asset = f"{video.output_base}.{primary_fmt}"
        if manifest:
            if (e := manifest.entries.get(primary_asset)) and e.protected:
                return None, f"protected video asset in manifest: {primary_asset}", None
            if (pe := manifest.entries.get(video.poster_output)) and pe.protected:
                return None, f"protected poster asset in manifest: {video.poster_output}", None
        caption = (video.caption or scene.title).strip()
        if len(caption) < 4:
            return None, None, f"Video marker {marker_id!r} caption too short (< 4 chars)"
        if scene.tier == "tier1-fixture" and _REAL_SOLVER_CLAIMS_RE.search(caption):
            return (
                None,
                None,
                (
                    f"Video marker {marker_id!r} (tier1-fixture) caption cannot claim "
                    f"real solve/EDA: {caption!r}"
                ),
            )
        rel_src = _rel_posix(md_path.parent, paths.repo_root / primary_asset)
        rel_poster = _rel_posix(md_path.parent, paths.repo_root / video.poster_output)
        attrs = [
            f'src="{_escape_attr(rel_src)}"',
            f'poster="{_escape_attr(rel_poster)}"',
            f'caption="{_escape_attr(caption)}"',
        ]
        if "mp4" in video.formats and primary_fmt != "mp4":
            mp4_asset = paths.repo_root / f"{video.output_base}.mp4"
            if mp4_asset.is_file():
                rel_mp4 = _rel_posix(md_path.parent, mp4_asset)
                attrs.append(f'mp4Src="{_escape_attr(rel_mp4)}"')
        return f"<DocDemoVideo {' '.join(attrs)} />", None, None

    return None, f"unmapped marker id: {marker_id}", None


def _matches_doc_filters(
    rel_md: str,
    doc_filters: list[str] | None,
    page_to_chapters: dict[str, set[str]],
) -> bool:
    if not doc_filters:
        return True
    chapters = page_to_chapters.get(rel_md, set())
    return any(filt in rel_md or filt in chapters for filt in doc_filters)


def sync_docs(
    paths: PipelinePaths,
    *,
    doc_filters: list[str] | None = None,
    check_only: bool = False,
) -> dict[str, Any]:
    """Update managed ``<!-- docs-media:begin/end -->`` blocks in ``docs/guide/<chapter>/*.md``."""
    rep = inventory.build_inventory(paths)
    manifest: ManifestFile | None = None
    if paths.manifest_path.is_file():
        manifest = load_manifest_file(paths.manifest_path)

    step_index, video_index = _build_marker_index(rep.all_scenes)

    page_to_chapters: dict[str, set[str]] = {}
    for ch in rep.docs_scan.chapters:
        sec_num = ch.item_label.split(" ", 1)[0]
        page_to_chapters.setdefault(ch.doc_page, set()).add(sec_num)
        page_to_chapters[ch.doc_page].add(str(ch.chapter_index))
    for scene in rep.all_scenes:
        if scene.chapter:
            for dp in scene.doc_pages:
                page_to_chapters.setdefault(dp, set()).add(scene.chapter)

    guide_root = paths.docs_guide_dir.resolve()
    updated_files: list[str] = []
    out_of_sync_files: list[str] = []
    skipped_protected: list[dict[str, str]] = []
    skipped_unmapped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    markers_checked = 0

    for md_path in sorted(guide_root.rglob("*.md")):
        if not _is_editable_chapter_doc(md_path, guide_root):
            continue
        rel_md = md_path.resolve().relative_to(paths.repo_root.resolve()).as_posix()
        if not _matches_doc_filters(rel_md, doc_filters, page_to_chapters):
            continue

        raw_bytes = md_path.read_bytes()
        newline = "\r\n" if b"\r\n" in raw_bytes else "\n"
        original_text = raw_bytes.decode("utf-8")
        if not _MANAGED_MARKER_RE.search(original_text):
            continue

        def _replace(
            match: re.Match[str],
            *,
            _md_path: Path = md_path,
            _rel_md: str = rel_md,
            _newline: str = newline,
        ) -> str:
            nonlocal markers_checked
            markers_checked += 1
            begin_tag, _quote, marker_id, old_body, end_tag = match.groups()
            rendered, skip_reason, err_msg = _render_managed_payload(
                marker_id,
                _md_path,
                paths,
                step_index,
                video_index,
                manifest,
            )
            if err_msg is not None:
                errors.append({"file": _rel_md, "marker_id": marker_id, "error": err_msg})
                return match.group(0)
            if rendered is None:
                if skip_reason and skip_reason.startswith("protected"):
                    skipped_protected.append(
                        {"file": _rel_md, "marker_id": marker_id, "reason": skip_reason}
                    )
                else:
                    skipped_unmapped.append(
                        {"file": _rel_md, "marker_id": marker_id, "reason": skip_reason or ""}
                    )
                return match.group(0)
            new_block = f"{begin_tag}{_newline}{rendered}{_newline}{end_tag}"
            if old_body.strip() == rendered.strip():
                return match.group(0)
            return new_block

        new_text = _MANAGED_MARKER_RE.sub(_replace, original_text)
        if new_text != original_text:
            out_of_sync_files.append(rel_md)
            if not check_only:
                md_path.write_bytes(new_text.encode("utf-8"))
                updated_files.append(rel_md)

    # Emit pending_review_diff.md / .json without fabricating prose
    ui_truth = verifier.extract_ui_ground_truth(paths)
    pending_items = verifier.collect_pending_review_diffs(
        paths, ui_truth=ui_truth, scenes=rep.all_scenes
    )
    if doc_filters:
        pending_items = [
            item
            for item in pending_items
            if _matches_doc_filters(item.doc_page, doc_filters, page_to_chapters)
        ]
    pending_md, pending_json = verifier.write_pending_review_reports(paths, pending_items)

    ok = len(errors) == 0 and (not check_only or len(out_of_sync_files) == 0)
    return {
        "ok": ok,
        "check_only": check_only,
        "markers_checked": markers_checked,
        "updated_files": updated_files,
        "out_of_sync_files": out_of_sync_files,
        "skipped_protected": skipped_protected,
        "skipped_unmapped": skipped_unmapped,
        "errors": errors,
        "pending_review_diffs_count": len(pending_items),
        "pending_review_diff_md": str(pending_md),
        "pending_review_diff_json": str(pending_json),
    }


def execute_cli_sync(args: Any, paths: PipelinePaths) -> int:
    doc_filters = list(getattr(args, "doc", None) or [])
    check_only = bool(getattr(args, "check", False))
    result = sync_docs(paths, doc_filters=doc_filters or None, check_only=check_only)
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status = "OK" if result["ok"] else "FAILED"
        mode = "check" if check_only else "sync"
        print(f"EprjPhys Docs Sync ({mode}: {status})")
        print(f"  Markers checked: {result['markers_checked']}")
        print(f"  Updated files:   {len(result['updated_files'])}")
        print(f"  Out-of-sync:     {len(result['out_of_sync_files'])}")
        print(f"  Protected skip:  {len(result['skipped_protected'])}")
        print(
            f"  Pending review:  {result['pending_review_diffs_count']} items -> "
            f"{result['pending_review_diff_md']}"
        )
        for err in result["errors"]:
            print(f"  [ERROR] {err['file']}#{err['marker_id']}: {err['error']}")
    return 0 if result["ok"] else 1

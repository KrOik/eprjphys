"""Repository documentation, asset, scene, and dependency partition inventory."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import PipelinePaths
from .schema import (
    DependencyMapFile,
    NonAutomatableFile,
    SceneFile,
    SceneSpec,
    load_dependency_map,
    load_non_automatable,
    load_scene_file,
)

_CHAPTER_LINK_RE = re.compile(r"\[(\d+\.\d+ [^\]]+)\]\((/[^)]+)\)")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_HTML_IMG_RE = re.compile(r"<img\b[^>]*\bsrc=[\"']([^\"']+)[\"']", re.IGNORECASE)
_VIDEO_TAG_RE = re.compile(r"<DocDemoVideo\b([^>]+)/?>", re.IGNORECASE)
_ATTR_SRC_RE = re.compile(r"\b(?:src|poster)=[\"']([^\"']+)[\"']", re.IGNORECASE)

_EXCLUDED_ROOT_MDS = frozenset(
    {
        "docs/guide/README.md",
        "docs/guide/index.md",
        "docs/guide/WRITING_GUIDE.md",
        "docs/guide/_template.md",
    }
)
_ROOT_SIDEBAR_PAGES = (
    "docs/guide/disclaimer.md",
    "docs/guide/backend-disclaimer.md",
    "docs/guide/telemetry-policy.md",
    "docs/guide/agent-mcp-architecture.md",
)


class InventoryCoverageError(AssertionError):
    """Raised when documentation pages or assets fail 100% partition coverage."""


@dataclass(frozen=True, slots=True)
class ChapterPageInfo:
    chapter_index: int
    chapter_title: str
    item_label: str
    link: str
    doc_page: str  # repo-relative, e.g. docs/guide/physics/heatmap-and-layers.md

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class DocsGuideScan:
    chapters: list[ChapterPageInfo]
    tracked_pages: list[str]
    all_markdown_files: list[str]
    page_assets: dict[str, list[str]]
    referenced_assets: list[str]
    all_disk_assets: list[str]
    orphan_assets: list[str]
    broken_asset_refs: dict[str, list[str]]
    pages_without_assets: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class InventoryReport:
    repo_root: str
    docs_scan: DocsGuideScan
    dependency_map: DependencyMapFile
    scene_files: list[SceneFile]
    non_automatable: NonAutomatableFile
    page_owners: dict[str, list[str]] = field(default_factory=dict)
    asset_owners: dict[str, list[str]] = field(default_factory=dict)
    uncovered_pages: list[str] = field(default_factory=list)
    uncovered_assets: list[str] = field(default_factory=list)
    pending_pages: list[str] = field(default_factory=list)
    pending_assets: list[str] = field(default_factory=list)
    asset_conflicts: dict[str, list[str]] = field(default_factory=dict)

    @property
    def all_scenes(self) -> list[SceneSpec]:
        scenes: list[SceneSpec] = []
        for sf in self.scene_files:
            scenes.extend(sf.scenes)
        return scenes

    def summary_dict(self) -> dict[str, Any]:
        return {
            "chapter_pages_count": len(self.docs_scan.chapters),
            "tracked_pages_count": len(self.docs_scan.tracked_pages),
            "all_markdown_files_count": len(self.docs_scan.all_markdown_files),
            "referenced_assets_count": len(self.docs_scan.referenced_assets),
            "all_disk_assets_count": len(self.docs_scan.all_disk_assets),
            "orphan_assets_count": len(self.docs_scan.orphan_assets),
            "broken_asset_refs_count": len(self.docs_scan.broken_asset_refs),
            "scenes_count": len(self.all_scenes),
            "non_automatable_entries_count": len(self.non_automatable.entries),
            "uncovered_pages": self.uncovered_pages,
            "uncovered_assets": self.uncovered_assets,
            "pending_pages_count": len(self.pending_pages),
            "pending_assets_count": len(self.pending_assets),
            "asset_conflicts": self.asset_conflicts,
        }


def parse_readme_chapters(readme_path: Path) -> list[ChapterPageInfo]:
    """Parse ``docs/guide/README.md`` ``## 板块导航`` matching VitePress ``readTutorials()``."""
    text = readme_path.read_text(encoding="utf-8")
    if "## 板块导航" not in text:
        raise ValueError(f"Missing '## 板块导航' heading in {readme_path}")
    after = text.split("## 板块导航", 1)[1]
    nav_section = re.split(r"^## ", after, maxsplit=1, flags=re.MULTILINE)[0]
    chapter_blocks = re.split(r"^### ", nav_section, flags=re.MULTILINE)[1:]

    pages: list[ChapterPageInfo] = []
    for ch_idx, block in enumerate(chapter_blocks, 1):
        title = block.split("\n", 1)[0].strip()
        items = _CHAPTER_LINK_RE.findall(block)
        if not items:
            raise ValueError(f"Chapter {ch_idx} ({title}) has no tutorial links")
        for item_idx, (label, link) in enumerate(items, 1):
            expected_prefix = f"{ch_idx}.{item_idx} "
            if not label.startswith(expected_prefix):
                raise ValueError(
                    f"Chapter {ch_idx} numbering gap: expected {expected_prefix!r}, got {label!r}"
                )
            clean_link = link.split("#", 1)[0].split("?", 1)[0].rstrip("/")
            doc_page = f"docs/guide/{clean_link.lstrip('/')}.md"
            pages.append(
                ChapterPageInfo(
                    chapter_index=ch_idx,
                    chapter_title=title,
                    item_label=label,
                    link=link,
                    doc_page=doc_page,
                )
            )
    return pages


def _extract_asset_targets(md_text: str) -> list[str]:
    targets: list[str] = []
    for match in _MD_IMAGE_RE.finditer(md_text):
        targets.append(match.group(1))
    for match in _HTML_IMG_RE.finditer(md_text):
        targets.append(match.group(1))
    for match in _VIDEO_TAG_RE.finditer(md_text):
        attrs = match.group(1)
        for attr_match in _ATTR_SRC_RE.finditer(attrs):
            targets.append(attr_match.group(1))
    return targets


def scan_docs_guide(docs_guide_dir: Path, *, repo_root: Path | None = None) -> DocsGuideScan:
    """Enumerate all Markdown pages, referenced assets, and disk assets in ``docs/guide``."""
    guide_root = docs_guide_dir.resolve()
    root = (repo_root or guide_root.parents[1]).resolve()
    readme_path = guide_root / "README.md"
    chapters = parse_readme_chapters(readme_path)

    all_md_paths: list[Path] = []
    for md_path in sorted(guide_root.rglob("*.md")):
        if any(part in {"node_modules", ".vitepress"} for part in md_path.parts):
            continue
        all_md_paths.append(md_path)

    all_markdown_files = [p.relative_to(root).as_posix() for p in all_md_paths]

    page_assets: dict[str, list[str]] = {}
    referenced_set: set[str] = set()
    broken_asset_refs: dict[str, list[str]] = {}

    for md_path in all_md_paths:
        rel_md = md_path.relative_to(root).as_posix()
        text = md_path.read_text(encoding="utf-8")
        found_assets: list[str] = []
        for raw_target in _extract_asset_targets(text):
            if raw_target.startswith(("http://", "https://", "data:", "#")):
                continue
            clean = raw_target.split("#", 1)[0].split("?", 1)[0]
            if not clean:
                continue
            if clean.startswith("/"):
                resolved = (guide_root / clean.lstrip("/")).resolve()
            else:
                resolved = (md_path.parent / clean).resolve()
            if not resolved.is_relative_to(guide_root):
                continue
            rel_guide = resolved.relative_to(guide_root).as_posix()
            if not rel_guide.startswith("assets/"):
                continue
            repo_rel_asset = f"docs/guide/{rel_guide}"
            if resolved.is_file():
                found_assets.append(repo_rel_asset)
                referenced_set.add(repo_rel_asset)
            else:
                broken_asset_refs.setdefault(rel_md, []).append(repo_rel_asset)
        page_assets[rel_md] = list(dict.fromkeys(found_assets))

    assets_dir = guide_root / "assets"
    all_disk_assets = (
        sorted(
            p.relative_to(root).as_posix()
            for p in assets_dir.rglob("*")
            if p.is_file() and p.suffix.lower() != ".md"
        )
        if assets_dir.is_dir()
        else []
    )
    orphan_assets = sorted(a for a in all_disk_assets if a not in referenced_set)

    tracked_pages: list[str] = [ch.doc_page for ch in chapters]
    for root_page in _ROOT_SIDEBAR_PAGES:
        if (root / root_page).is_file() and root_page not in tracked_pages:
            tracked_pages.append(root_page)

    pages_without_assets = [
        p for p in tracked_pages if not page_assets.get(p)
    ]

    return DocsGuideScan(
        chapters=chapters,
        tracked_pages=tracked_pages,
        all_markdown_files=all_markdown_files,
        page_assets=page_assets,
        referenced_assets=sorted(referenced_set),
        all_disk_assets=all_disk_assets,
        orphan_assets=orphan_assets,
        broken_asset_refs=broken_asset_refs,
        pages_without_assets=pages_without_assets,
    )


def load_all_scene_files(scenes_dir: Path) -> list[SceneFile]:
    """Load and validate all YAML scene files under ``docs/pipeline/scenes/``."""
    if not scenes_dir.is_dir():
        return []
    files = sorted(list(scenes_dir.glob("*.yaml")) + list(scenes_dir.glob("*.yml")))
    return [load_scene_file(p) for p in files]


def build_inventory(paths: PipelinePaths) -> InventoryReport:
    """Build complete partition coverage and dependency inventory."""
    docs_scan = scan_docs_guide(paths.docs_guide_dir, repo_root=paths.repo_root)
    dep_map = (
        load_dependency_map(paths.dependency_map_path)
        if paths.dependency_map_path.is_file()
        else DependencyMapFile()
    )
    non_auto = (
        load_non_automatable(paths.non_automatable_path)
        if paths.non_automatable_path.is_file()
        else NonAutomatableFile()
    )
    scene_files = load_all_scene_files(paths.scenes_dir)

    page_owners: dict[str, list[str]] = {}
    asset_owners: dict[str, list[str]] = {}
    scene_pages: set[str] = set()
    scene_assets: set[str] = set()

    for sf in scene_files:
        for scene in sf.scenes:
            owner_tag = f"scene:{sf.module}:{scene.id}"
            for page in scene.doc_pages:
                scene_pages.add(page)
                page_owners.setdefault(page, []).append(owner_tag)
            for asset in scene.declared_assets():
                scene_assets.add(asset)
                asset_owners.setdefault(asset, []).append(owner_tag)

    permanent_asset_owners: dict[str, list[str]] = {}
    pending_pages: set[str] = set()
    pending_assets: set[str] = set()

    for entry in non_auto.entries:
        owner_tag = f"non_automatable:{entry.category}:{entry.id}"
        if entry.category == "planned-automation":
            if entry.doc_page and entry.doc_page not in scene_pages:
                pending_pages.add(entry.doc_page)
                page_owners.setdefault(entry.doc_page, []).append(owner_tag)
            for asset in entry.assets:
                if asset not in scene_assets:
                    pending_assets.add(asset)
                    asset_owners.setdefault(asset, []).append(owner_tag)
        else:
            if entry.doc_page:
                page_owners.setdefault(entry.doc_page, []).append(owner_tag)
            for asset in entry.assets:
                asset_owners.setdefault(asset, []).append(owner_tag)
                permanent_asset_owners.setdefault(asset, []).append(owner_tag)

    asset_conflicts: dict[str, list[str]] = {}
    for asset, owners in asset_owners.items():
        if asset in scene_assets and asset in permanent_asset_owners:
            asset_conflicts[asset] = owners

    uncovered_pages = sorted(
        page for page in docs_scan.tracked_pages if page not in page_owners
    )
    uncovered_assets = sorted(
        asset for asset in docs_scan.referenced_assets if asset not in asset_owners
    )

    return InventoryReport(
        repo_root=str(paths.repo_root),
        docs_scan=docs_scan,
        dependency_map=dep_map,
        scene_files=scene_files,
        non_automatable=non_auto,
        page_owners=page_owners,
        asset_owners=asset_owners,
        uncovered_pages=uncovered_pages,
        uncovered_assets=uncovered_assets,
        pending_pages=sorted(pending_pages),
        pending_assets=sorted(pending_assets),
        asset_conflicts=asset_conflicts,
    )


def assert_full_coverage(
    report: InventoryReport,
    *,
    require_zero_pending: bool = False,
) -> None:
    """Assert 100% partition coverage of tracked tutorial pages and referenced assets."""
    problems: list[str] = []
    if report.uncovered_pages:
        problems.append(
            f"Uncovered tutorial pages ({len(report.uncovered_pages)}): "
            + ", ".join(report.uncovered_pages[:10])
        )
    if report.uncovered_assets:
        problems.append(
            f"Uncovered referenced assets ({len(report.uncovered_assets)}): "
            + ", ".join(report.uncovered_assets[:10])
        )
    if report.asset_conflicts:
        problems.append(
            f"Conflicting asset ownership ({len(report.asset_conflicts)}): "
            + ", ".join(sorted(report.asset_conflicts)[:10])
        )
    if report.docs_scan.broken_asset_refs:
        problems.append(
            f"Broken asset references ({len(report.docs_scan.broken_asset_refs)} pages)"
        )
    if require_zero_pending and (report.pending_pages or report.pending_assets):
        problems.append(
            f"Pending automation entries remain: {len(report.pending_pages)} pages, "
            f"{len(report.pending_assets)} assets"
        )
    if problems:
        raise InventoryCoverageError("; ".join(problems))

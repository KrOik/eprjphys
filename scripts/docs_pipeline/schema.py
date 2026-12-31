"""Strict Pydantic v2 schemas for declarative tutorial scenes, provenance, and maps."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

TierType = Literal["tier1-fixture", "tier2-backend", "tier3-host"]
ManifestTierType = Literal["tier1-fixture", "tier2-backend", "tier3-host", "reference-static"]
ThemeType = Literal["dark", "light"]
EditionType = Literal["standard", "advanced"]
NonAutomatableCategory = Literal[
    "tier3-host",
    "reference-static",
    "text-only",
    "planned-automation",
]

_SAFE_SCENE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_REAL_SOLVER_CLAIMS_RE = re.compile(
    r"(?:real_solver|实算|真实求解|真实\s*EDA|jlc_eda_pro)",
    re.IGNORECASE,
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class ViewportSpec(_StrictModel):
    width: int = Field(default=1440, ge=320, le=3840)
    height: int = Field(default=900, ge=240, le=2160)
    dpr: float = Field(default=1.0, ge=1.0, le=3.0)


class WaitSpec(_StrictModel):
    selector: str | None = None
    text_regex: str | None = None
    network_idle_api: str | None = None
    canvas_settled: bool = False
    fonts_ready: bool = True
    timeout_ms: int = Field(default=20000, ge=500, le=120000)
    delay_ms: int = Field(default=0, ge=0, le=30000)


class AnnotationSpec(_StrictModel):
    type: Literal["box", "arrow", "badge", "highlight"] = "box"
    target: str = Field(min_length=1)
    label: str = Field(min_length=1)
    placement: Literal[
        "top-outside",
        "bottom-outside",
        "left-outside",
        "right-outside",
        "auto",
    ] = "auto"
    color: str | None = None


class StepSpec(_StrictModel):
    action: str = Field(min_length=1)
    name: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    wait: WaitSpec | None = None
    output: str | None = None
    alt: str | None = None
    annotations: list[AnnotationSpec] = Field(default_factory=list)
    selector: str | None = None
    clip: dict[str, float] | None = None
    full_page: bool = False
    optional: bool = False

    @model_validator(mode="after")
    def _validate_capture_fields(self) -> StepSpec:
        if self.output is not None and not self.output.startswith("docs/guide/assets/"):
            raise ValueError(
                f"Step output must live under 'docs/guide/assets/': got {self.output!r}"
            )
        return self


class VideoSegmentSpec(_StrictModel):
    step_index: int = Field(ge=0)
    mode: Literal["realtime", "speedup", "pause"] = "realtime"
    badge: str | None = None
    speed_factor: float | None = Field(default=None, gt=0.1, le=20.0)
    max_wait_display_s: float | None = Field(default=None, gt=0.0, le=20.0)
    click_ripple: bool = False
    hold_ms: int = Field(default=0, ge=0, le=10000)


class VideoSpec(_StrictModel):
    id: str = Field(min_length=1)
    enabled: bool = True
    fps: int = Field(default=15, ge=12, le=24)
    min_duration_s: float = Field(default=5.0, ge=1.0, le=60.0)
    max_duration_s: float = Field(default=20.0, ge=2.0, le=120.0)
    formats: list[Literal["mp4", "webm", "webp", "gif"]] = Field(
        default_factory=lambda: ["webm", "mp4"]
    )
    poster_output: str = Field(min_length=1)
    output_base: str = Field(min_length=1)
    caption: str | None = None
    segments: list[VideoSegmentSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_video(self) -> VideoSpec:
        if self.min_duration_s > self.max_duration_s:
            raise ValueError("video.min_duration_s must be <= video.max_duration_s")
        if not self.formats:
            raise ValueError("video.formats must not be empty")
        if not self.poster_output.startswith("docs/guide/assets/"):
            raise ValueError("video.poster_output must live under 'docs/guide/assets/'")
        if not self.output_base.startswith("docs/guide/assets/"):
            raise ValueError("video.output_base must live under 'docs/guide/assets/'")
        return self


class PrerequisitesSpec(_StrictModel):
    requires_backend: bool = False
    requires_eda_host: bool = False
    requires_ffmpeg: bool = False


class ExpectedUiState(_StrictModel):
    visible_selectors: list[str] = Field(default_factory=list)
    hidden_selectors: list[str] = Field(default_factory=list)
    no_truncation_selectors: list[str] = Field(default_factory=list)
    text_assertions: dict[str, str] = Field(default_factory=dict)


class SuccessCriteria(_StrictModel):
    zero_console_errors: bool = True
    zero_page_errors: bool = True
    zero_http_4xx_5xx: bool = True
    backend_solve_status: str | None = None
    max_image_bytes: int = Field(default=716800, ge=1024, le=2 * 1024 * 1024)
    max_video_bytes: int = Field(default=1572864, ge=4096, le=2 * 1024 * 1024)
    min_sharpness: float = Field(default=15.0, ge=0.0)


class CleanupSpec(_StrictModel):
    reset_storage: bool = True
    close_modals: bool = True
    clear_highlights: bool = True


class SceneSpec(_StrictModel):
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    chapter: str | None = None
    doc_pages: list[str] = Field(default_factory=list)
    tier: TierType = "tier2-backend"
    data_source: str = Field(min_length=1)
    simulated_host: bool = False
    prerequisites: PrerequisitesSpec = Field(default_factory=PrerequisitesSpec)
    demo_project: str = "tutorial_daplink"
    viewport: ViewportSpec = Field(default_factory=ViewportSpec)
    theme: ThemeType = "dark"
    zoom_pct: int = Field(default=100, ge=75, le=130)
    edition: EditionType = "advanced"
    initial_state: dict[str, Any] = Field(default_factory=dict)
    api_overrides: dict[str, Any] = Field(default_factory=dict)
    steps: list[StepSpec] = Field(min_length=1)
    video: VideoSpec | None = None
    expected_ui_state: ExpectedUiState = Field(default_factory=ExpectedUiState)
    success_criteria: SuccessCriteria = Field(default_factory=SuccessCriteria)
    cleanup: CleanupSpec = Field(default_factory=CleanupSpec)
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None

    @model_validator(mode="after")
    def _validate_scene_invariants(self) -> SceneSpec:
        if not _SAFE_SCENE_ID_RE.match(self.id):
            raise ValueError(
                f"Scene id {self.id!r} must match {_SAFE_SCENE_ID_RE.pattern}"
            )
        if self.tier == "tier1-fixture":
            if _REAL_SOLVER_CLAIMS_RE.search(self.data_source):
                raise ValueError(
                    f"Tier 1 scene {self.id!r} cannot claim real solver/EDA in data_source"
                )
            for step in self.steps:
                if step.alt and _REAL_SOLVER_CLAIMS_RE.search(step.alt):
                    raise ValueError(
                        f"Tier 1 scene {self.id!r} step alt text cannot claim real solver/EDA"
                    )
            if self.video and self.video.caption and _REAL_SOLVER_CLAIMS_RE.search(
                self.video.caption
            ):
                raise ValueError(
                    f"Tier 1 scene {self.id!r} video caption cannot claim real solver/EDA"
                )
        for doc_page in self.doc_pages:
            if not doc_page.startswith("docs/guide/") or not doc_page.endswith(".md"):
                raise ValueError(
                    f"doc_page must be 'docs/guide/<...>.md': got {doc_page!r}"
                )
        return self

    def declared_assets(self) -> list[str]:
        """Return all repository-relative asset paths produced by this scene."""
        assets: list[str] = []
        for step in self.steps:
            if step.output:
                assets.append(step.output)
        if self.video and self.video.enabled:
            assets.append(self.video.poster_output)
            for fmt in self.video.formats:
                assets.append(f"{self.video.output_base}.{fmt}")
        return list(dict.fromkeys(assets))


class SceneFile(_StrictModel):
    schema_version: Literal[1] = 1
    module: str = Field(min_length=1)
    default_tier: TierType = "tier2-backend"
    default_demo_project: str = "tutorial_daplink"
    scenes: list[SceneSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_unique_ids(self) -> SceneFile:
        seen: set[str] = set()
        for scene in self.scenes:
            if scene.id in seen:
                raise ValueError(f"Duplicate scene id {scene.id!r} in module {self.module!r}")
            seen.add(scene.id)
        return self


class ManifestEntry(_StrictModel):
    asset_path: str = Field(min_length=1)
    scene_id: str | None = None
    doc_pages: list[str] = Field(default_factory=list)
    tier: ManifestTierType
    data_source: str = Field(min_length=1)
    simulated_host: bool = False
    solver_version: str | None = None
    board_sha256: str | None = None
    sha256: str = Field(min_length=64, max_length=64)
    input_signature: str | None = None
    width: int = Field(default=0, ge=0)
    height: int = Field(default=0, ge=0)
    bytes: int = Field(default=0, ge=0)
    duration_s: float | None = Field(default=None, ge=0.0)
    fps: float | None = Field(default=None, ge=0.0)
    protected: bool = False
    timestamp: str = Field(min_length=1)
    kind: Literal["image", "video", "poster"] = "image"

    @model_validator(mode="after")
    def _validate_provenance(self) -> ManifestEntry:
        if not self.asset_path.startswith("docs/guide/assets/"):
            raise ValueError(
                f"Manifest asset_path must live under 'docs/guide/assets/': {self.asset_path!r}"
            )
        if self.tier == "tier1-fixture" and _REAL_SOLVER_CLAIMS_RE.search(self.data_source):
            raise ValueError(
                f"Manifest entry {self.asset_path!r} (tier1-fixture) "
                "cannot claim real solver/EDA"
            )
        return self


class ManifestFile(_StrictModel):
    schema_version: Literal[1] = 1
    generated_at: str = Field(min_length=1)
    entries: dict[str, ManifestEntry] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_keys(self) -> ManifestFile:
        for key, entry in self.entries.items():
            if key != entry.asset_path:
                raise ValueError(
                    f"Manifest key {key!r} does not match entry.asset_path {entry.asset_path!r}"
                )
        return self


class ModuleDependencySpec(_StrictModel):
    title: str = Field(min_length=1)
    chapters: list[str] = Field(default_factory=list)
    doc_dirs: list[str] = Field(default_factory=list)
    doc_pages: list[str] = Field(default_factory=list)
    asset_dirs: list[str] = Field(default_factory=list)
    cli_domains: list[str] = Field(default_factory=list)
    workspace_ids: list[str] = Field(default_factory=list)
    scene_files: list[str] = Field(default_factory=list)
    trigger_groups: list[str] = Field(default_factory=list)


class DependencyMapFile(_StrictModel):
    schema_version: Literal[1] = 1
    description: str = ""
    global_trigger_groups: list[str] = Field(default_factory=list)
    modules: dict[str, ModuleDependencySpec] = Field(default_factory=dict)


class NonAutomatableEntry(_StrictModel):
    id: str = Field(min_length=1)
    category: NonAutomatableCategory
    doc_page: str | None = None
    chapter: str | None = None
    title: str | None = None
    assets: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1)
    next_step: str = Field(min_length=1)
    protected: bool = True
    target_module: str | None = None
    target_tier: TierType | None = None

    @model_validator(mode="after")
    def _validate_paths(self) -> NonAutomatableEntry:
        if self.doc_page is not None and not self.doc_page.startswith("docs/guide/"):
            raise ValueError(f"doc_page must start with 'docs/guide/': {self.doc_page!r}")
        for asset in self.assets:
            if not asset.startswith("docs/guide/assets/"):
                raise ValueError(
                    f"asset must start with 'docs/guide/assets/': {asset!r}"
                )
        return self


class NonAutomatableFile(_StrictModel):
    schema_version: Literal[1] = 1
    description: str = ""
    entries: list[NonAutomatableEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_unique_ids(self) -> NonAutomatableFile:
        seen: set[str] = set()
        for entry in self.entries:
            if entry.id in seen:
                raise ValueError(f"Duplicate non_automatable entry id: {entry.id!r}")
            seen.add(entry.id)
        return self


def load_scene_file(path: Path) -> SceneFile:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        raise ValueError(f"Empty scene YAML file: {path}")
    return SceneFile.model_validate(raw)


def load_manifest_file(path: Path) -> ManifestFile:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return ManifestFile.model_validate(raw)


def save_manifest_file(path: Path, manifest: ManifestFile) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def load_dependency_map(path: Path) -> DependencyMapFile:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return DependencyMapFile.model_validate(raw)


def load_non_automatable(path: Path) -> NonAutomatableFile:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return NonAutomatableFile.model_validate(raw)

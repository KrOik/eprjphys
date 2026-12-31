"""EprjPhys Tutorial Automation Production & Maintenance Pipeline.

Provides schema models, repository inventory/partition coverage auditing,
environment diagnostics, privacy/leak scanning, and the unified CLI entrypoint.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "PipelinePaths",
    "doctor",
    "inventory",
    "privacy",
    "schema",
]

ENV_LOCAL_DIR = "EPRJPHYS_DOCS_PIPELINE_LOCAL_DIR"


def find_repo_root(start: Path | None = None) -> Path:
    """Resolve the repository root containing ``docs/guide`` and ``scripts``."""
    base = (start or Path(__file__)).resolve()
    for candidate in (base, *base.parents):
        if (candidate / "docs" / "guide" / "README.md").is_file() and (
            candidate / "pyproject.toml"
        ).is_file():
            return candidate
    return Path(__file__).resolve().parents[2]


@dataclass(frozen=True, slots=True)
class PipelinePaths:
    """Configurable filesystem paths for the tutorial automation pipeline."""

    repo_root: Path
    local_dir: Path

    @classmethod
    def from_repo_root(
        cls,
        repo_root: Path | None = None,
        *,
        local_dir: Path | None = None,
    ) -> PipelinePaths:
        root = (repo_root or find_repo_root()).resolve()
        if local_dir is not None:
            resolved_local = local_dir.resolve()
        else:
            env_dir = os.environ.get(ENV_LOCAL_DIR, "").strip()
            if env_dir:
                resolved_local = Path(env_dir).expanduser().resolve()
            else:
                local_rel = Path(".local") / "docs_pipeline"  # layout: allow-local-path
                resolved_local = (root / local_rel).resolve()
        return cls(repo_root=root, local_dir=resolved_local)

    @property
    def docs_dir(self) -> Path:
        return self.repo_root / "docs"

    @property
    def docs_guide_dir(self) -> Path:
        return self.docs_dir / "guide"

    @property
    def guide_readme_path(self) -> Path:
        return self.docs_guide_dir / "README.md"

    @property
    def guide_assets_dir(self) -> Path:
        return self.docs_guide_dir / "assets"

    @property
    def guide_package_json(self) -> Path:
        return self.docs_guide_dir / "package.json"

    @property
    def pipeline_dir(self) -> Path:
        return self.docs_dir / "pipeline"

    @property
    def scenes_dir(self) -> Path:
        return self.pipeline_dir / "scenes"

    @property
    def dependency_map_path(self) -> Path:
        return self.pipeline_dir / "dependency_map.json"

    @property
    def non_automatable_path(self) -> Path:
        return self.pipeline_dir / "non_automatable.json"

    @property
    def manifest_path(self) -> Path:
        return self.pipeline_dir / "manifest.json"

    @property
    def jlc_extension_dir(self) -> Path:
        return self.repo_root / "jlc-extension"

    @property
    def iframe_src_dir(self) -> Path:
        return self.jlc_extension_dir / "iframe" / "src"

    @property
    def iframe_html_path(self) -> Path:
        return self.jlc_extension_dir / "iframe" / "index.html"

    @property
    def host_dist_path(self) -> Path:
        return self.jlc_extension_dir / "dist" / "index.js"

    @property
    def build_iframe_script(self) -> Path:
        return self.jlc_extension_dir / "build_iframe.py"

    @property
    def tutorial_demo_dir(self) -> Path:
        return self.repo_root / "tests" / "fixtures" / "public" / "tutorial_demo"

    @property
    def staging_dir(self) -> Path:
        return self.local_dir / "staging"

    @property
    def diagnostics_dir(self) -> Path:
        return self.local_dir / "diagnostics"

    @property
    def reports_dir(self) -> Path:
        return self.local_dir / "reports"

    @property
    def cache_dir(self) -> Path:
        return self.local_dir / "cache"

    @property
    def raw_dir(self) -> Path:
        return self.local_dir / "raw"

    @property
    def last_failed_path(self) -> Path:
        return self.local_dir / "last_failed.json"


from . import doctor, inventory, privacy, schema  # noqa: E402

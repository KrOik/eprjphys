"""Incremental change detection, input signatures, and blast-radius resolution."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from . import PipelinePaths, inventory
from .schema import ManifestFile, SceneSpec, load_manifest_file

PIPELINE_RENDERER_VERSION = "1"

# Global triggers: any change here expands blast radius to ALL GUI tutorial scenes.
GLOBAL_TRIGGER_PATTERNS: tuple[str, ...] = (
    "jlc-extension/build_iframe.py",
    "jlc-extension/iframe/src/index.tpl.html",
    "jlc-extension/iframe/src/css/shell.css",
    "jlc-extension/iframe/src/css/components.css",
    "jlc-extension/iframe/src/html/shell_body.html",
    "jlc-extension/iframe/src/js/boot.js",
    "jlc-extension/iframe/src/js/router.js",
    "jlc-extension/iframe/src/js/components.js",
    "jlc-extension/iframe/src/js/shell_chrome.js",
    "jlc-extension/iframe/src/js/core_theme.js",
    "jlc-extension/iframe/src/js/core_state.js",
    "jlc-extension/iframe/src/js/store.js",
    "jlc-extension/iframe/src/js/term_help.js",
    "jlc-extension/iframe/src/js/bridge_protocol.js",
    "jlc-extension/iframe/src/js/bridge_client.js",
    "jlc-extension/iframe/src/js/progressive_runner.js",
    "jlc-extension/iframe/src/js/performance_guard.js",
    "src/eprjphys/report/design_tokens.py",
    "docs/pipeline/dependency_map.json",
)

# Per-module internal source, UI, solver, fixture, and declarative scene triggers.
MODULE_TRIGGER_PATTERNS: dict[str, tuple[str, ...]] = {
    "getting-started": (
        "jlc-extension/iframe/src/html/ws_physics.html",
        "jlc-extension/iframe/src/html/engine.html",
        "jlc-extension/iframe/src/html/physics_standard.html",
        "jlc-extension/iframe/src/js/ws_physics.js",
        "jlc-extension/iframe/src/js/workspace_standard.js",
        "jlc-extension/iframe/src/js/engine_controller.js",
        "jlc-extension/iframe/src/js/spotlight_guide.js",
        "src/eprjphys/demo/eprjphys_demo.epro2",
        "src/eprjphys/demo/power-intent.yaml",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/getting_started.yaml",
    ),
    "interface": (
        "jlc-extension/iframe/src/html/engine.html",
        "jlc-extension/iframe/src/html/about_workbench.html",
        "jlc-extension/iframe/src/html/shell_body.html",
        "jlc-extension/iframe/src/css/about_workbench.css",
        "jlc-extension/iframe/src/css/engine.css",
        "jlc-extension/iframe/src/js/engine_controller.js",
        "jlc-extension/iframe/src/js/physics_inspector.js",
        "jlc-extension/iframe/src/js/physics_intent.js",
        "jlc-extension/iframe/src/js/physics_pinout.js",
        "jlc-extension/iframe/src/js/about_*.js",
        "src/eprjphys/server/bridge/handlers_system.py",
        "src/eprjphys/server/bridge/inspect.py",
        "src/eprjphys/core/intent.py",
        "src/eprjphys/core/pinout.py",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/interface.yaml",
    ),
    "rules": (
        "jlc-extension/iframe/src/html/rules_modal.html",
        "jlc-extension/iframe/src/css/rules_modal.css",
        "jlc-extension/iframe/src/js/rules_config.js",
        "jlc-extension/iframe/src/js/manifest_rules_*.js",
        "jlc-extension/iframe/src/js/telemetry_watermark.js",
        "src/eprjphys/core/telemetry.py",
        "src/eprjphys/core/watermark.py",
        "src/eprjphys/report/rule_catalog.py",
        "docs/pipeline/scenes/rules.yaml",
    ),
    "physics": (
        "jlc-extension/iframe/src/html/ws_physics.html",
        "jlc-extension/iframe/src/html/physics_thermal.html",
        "jlc-extension/iframe/src/html/physics_standard.html",
        "jlc-extension/iframe/src/html/physics_advanced_studies.html",
        "jlc-extension/iframe/src/css/ws_physics.css",
        "jlc-extension/iframe/src/css/physics_thermal.css",
        "jlc-extension/iframe/src/css/physics_standard.css",
        "jlc-extension/iframe/src/js/ws_physics.js",
        "jlc-extension/iframe/src/js/physics_analysis.js",
        "jlc-extension/iframe/src/js/physics_board.js",
        "jlc-extension/iframe/src/js/physics_heatmap*.js",
        "jlc-extension/iframe/src/js/physics_thermal.js",
        "jlc-extension/iframe/src/js/physics_patching.js",
        "jlc-extension/iframe/src/js/physics_tabs.js",
        "jlc-extension/iframe/src/js/physics_widen.js",
        "jlc-extension/iframe/src/js/thermal_canvas.js",
        "jlc-extension/iframe/src/js/pcb_canvas_*.js",
        "src/eprjphys/server/bridge/analysis.py",
        "src/eprjphys/server/bridge/handlers_board.py",
        "src/eprjphys/server/bridge/handlers_whatif.py",
        "src/eprjphys/server/bridge/heatmaps.py",
        "src/eprjphys/server/thermal_study.py",
        "src/eprjphys/solvers/*.py",
        "tests/fixtures/public/tutorial_demo/*",
        "src/eprjphys/demo/*",
        "docs/pipeline/scenes/physics.yaml",
    ),
    "power-integrity": (
        "jlc-extension/iframe/src/css/integrity.css",
        "jlc-extension/iframe/src/js/integrity*.js",
        "src/eprjphys/core/capacitor_derating.py",
        "src/eprjphys/server/bridge/studies.py",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/power_integrity.yaml",
    ),
    "signal-integrity": (
        "jlc-extension/iframe/src/html/physics_advanced_studies.html",
        "jlc-extension/iframe/src/js/physics_impedance.js",
        "jlc-extension/iframe/src/js/physics_advanced_studies.js",
        "jlc-extension/iframe/src/js/foil_ac.js",
        "src/eprjphys/server/bridge/studies.py",
        "src/eprjphys/server/board_studies.py",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/signal_integrity.yaml",
    ),
    "gnd-return": (
        "jlc-extension/iframe/src/html/gnd_workbench.html",
        "jlc-extension/iframe/src/css/gnd_workbench.css",
        "jlc-extension/iframe/src/js/gnd_*.js",
        "src/eprjphys/server/bridge/handler.py",
        "src/eprjphys/server/bridge/studies.py",
        "src/eprjphys/solvers/*.py",
        "tests/fixtures/public/tutorial_demo/*",
        "tests/fixtures/public/mini_4layer.eprj3",
        "docs/pipeline/scenes/gnd_return.yaml",
    ),
    "topology": (
        "jlc-extension/iframe/src/html/topology_workbench.html",
        "jlc-extension/iframe/src/css/topology_workbench.css",
        "jlc-extension/iframe/src/css/topology_styles.css",
        "jlc-extension/iframe/src/js/topology_*.js",
        "src/eprjphys/core/topology*.py",
        "src/eprjphys/report/topology_report.py",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/topology.yaml",
    ),
    "silkscreen": (
        "jlc-extension/iframe/src/html/silkscreen_workbench.html",
        "jlc-extension/iframe/src/css/silkscreen_workbench.css",
        "jlc-extension/iframe/src/js/silkscreen_*.js",
        "docs/pipeline/scenes/silkscreen.yaml",
    ),
    "filter-esd": (
        "jlc-extension/iframe/src/html/filter_workbench.html",
        "jlc-extension/iframe/src/css/filter_workbench.css",
        "jlc-extension/iframe/src/js/filter_*.js",
        "src/eprjphys/server/bridge/inspect.py",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/filter_esd.yaml",
    ),
    "review": (
        "jlc-extension/iframe/src/css/ws_review.css",
        "jlc-extension/iframe/src/js/ws_review.js",
        "jlc-extension/iframe/src/js/physics_comparison.js",
        "src/eprjphys/server/bridge/handlers_vcs.py",
        "src/eprjphys/report/board_diff.py",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/review.yaml",
    ),
    "signoff": (
        "jlc-extension/iframe/src/css/ws_signoff.css",
        "jlc-extension/iframe/src/js/ws_signoff*.js",
        "src/eprjphys/server/bridge/handlers_gates.py",
        "src/eprjphys/core/gate_findings.py",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/signoff.yaml",
    ),
    "versions": (
        "jlc-extension/iframe/src/css/ws_versions.css",
        "jlc-extension/iframe/src/js/ws_versions.js",
        "jlc-extension/iframe/src/js/vcs_client.js",
        "src/eprjphys/server/bridge/handlers_vcs.py",
        "src/eprjphys/vcs/*.py",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/versions.yaml",
    ),
    "analytics": (
        "jlc-extension/iframe/src/css/ws_analytics.css",
        "jlc-extension/iframe/src/js/ws_analytics.js",
        "src/eprjphys/server/bridge/handlers_vcs.py",
        "src/eprjphys/report/summary.py",
        "tests/fixtures/public/tutorial_demo/*",
        "docs/pipeline/scenes/analytics.yaml",
    ),
    "automation": (
        "src/eprjphys/naming.py",
        "src/eprjphys/cli/*.py",
        "src/eprjphys/mcp/*.py",
        "src/eprjphys/pipeline.py",
        "docs/pipeline/scenes/automation.yaml",
    ),
    "notes": (
        "docs/guide/notes/*.md",
    ),
}

_DEMO_PROJECT_FILES: dict[str, tuple[str, ...]] = {
    "tutorial_daplink": (
        "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        "tests/fixtures/public/tutorial_demo/power-intent.yaml",
    ),
    "builtin_demo": (
        "src/eprjphys/demo/eprjphys_demo.epro2",
        "src/eprjphys/demo/power-intent.yaml",
    ),
    "mini_4layer": (
        "tests/fixtures/public/mini_4layer.eprj3",
    ),
    "revision_pair": (
        "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        "tests/fixtures/public/tutorial_demo/daplink_sanitized_v2.epro2",
        "tests/fixtures/public/tutorial_demo/power-intent.yaml",
    ),
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _expand_trigger_files(repo_root: Path, patterns: tuple[str, ...]) -> list[Path]:
    matched: dict[str, Path] = {}
    for pattern in patterns:
        norm = pattern.replace("\\", "/")
        if "*" in norm or "?" in norm or "[" in norm:
            for candidate in sorted(repo_root.glob(norm)):
                if candidate.is_file():
                    rel = candidate.relative_to(repo_root).as_posix()
                    matched[rel] = candidate
        else:
            candidate = repo_root / norm
            if candidate.is_file():
                matched[norm] = candidate
    return [matched[k] for k in sorted(matched)]


def _infer_scene_module(scene: SceneSpec, paths: PipelinePaths) -> str:
    if paths.scenes_dir.is_dir():
        for sf in inventory.load_all_scene_files(paths.scenes_dir):
            for candidate in sf.scenes:
                if candidate.id == scene.id:
                    return sf.module
    return ""


def _resolve_demo_fixture_files(scene: SceneSpec, paths: PipelinePaths) -> list[Path]:
    rel_candidates: list[str] = list(_DEMO_PROJECT_FILES.get(scene.demo_project, ()))
    if scene.tier == "tier1-fixture" or scene.data_source.startswith("fixture:"):
        rel_candidates.append("tests/fixtures/public/tutorial_demo/tier1_fixtures.json")
        if scene.data_source.startswith("fixture:"):
            fixture_rel = scene.data_source.split(":", 1)[1].strip()
            if fixture_rel and not fixture_rel.startswith("/"):
                rel_candidates.append(fixture_rel)
    elif scene.data_source.startswith("real_solver:"):
        board_rel = scene.data_source.split(":", 1)[1].strip()
        if board_rel and not board_rel.startswith("/"):
            rel_candidates.append(board_rel)

    resolved: dict[str, Path] = {}
    for rel in rel_candidates:
        cand = (paths.repo_root / rel).resolve()
        if cand.is_file() and cand.is_relative_to(paths.repo_root.resolve()):
            resolved[cand.relative_to(paths.repo_root.resolve()).as_posix()] = cand
    return [resolved[k] for k in sorted(resolved)]


def compute_scene_input_signature(
    scene: SceneSpec,
    module: str,
    paths: PipelinePaths,
    *,
    renderer_version: str = PIPELINE_RENDERER_VERSION,
) -> str:
    """Compute a deterministic SHA-256 over all inputs affecting *scene*."""
    resolved_module = module or _infer_scene_module(scene, paths)
    repo_root = paths.repo_root.resolve()

    patterns: list[str] = list(GLOBAL_TRIGGER_PATTERNS)
    if resolved_module in MODULE_TRIGGER_PATTERNS:
        patterns.extend(MODULE_TRIGGER_PATTERNS[resolved_module])
    if resolved_module:
        snake_mod = resolved_module.replace("-", "_")
        patterns.append(f"docs/pipeline/scenes/{snake_mod}.yaml")
        patterns.append(f"docs/pipeline/scenes/{resolved_module}.yaml")

    trigger_files = _expand_trigger_files(repo_root, tuple(patterns))
    trigger_hashes = {
        p.relative_to(repo_root).as_posix(): sha256_file(p)
        for p in trigger_files
    }

    demo_files = _resolve_demo_fixture_files(scene, paths)
    demo_hashes = {
        p.relative_to(repo_root).as_posix(): sha256_file(p)
        for p in demo_files
    }

    canonical_payload: dict[str, Any] = {
        "renderer_version": renderer_version,
        "module": resolved_module,
        "scene": scene.model_dump(mode="json"),
        "trigger_hashes": trigger_hashes,
        "iframe_built": paths.iframe_html_path.is_file(),
        "demo_fixture_hashes": demo_hashes,
    }
    encoded = json.dumps(
        canonical_payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256_bytes(encoded)


def _matches_any_pattern(rel_path: str, patterns: tuple[str, ...]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    for pattern in patterns:
        pat = pattern.replace("\\", "/").lstrip("./")
        if fnmatch.fnmatch(norm, pat):
            return True
    return False


def _git_changed_files(repo_root: Path, base_ref: str | None = None) -> list[str] | None:
    """Return changed repo-relative paths via git, or ``None`` if git worktree is absent."""
    if not (repo_root / ".git").exists():
        return None
    try:
        inside = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--is-inside-work-tree"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    except OSError:
        return None
    if inside.returncode != 0 or inside.stdout.strip().lower() != "true":
        return None

    changed: set[str] = set()
    commands: list[list[str]] = [
        ["git", "-C", str(repo_root), "-c", "core.quotepath=false", "diff", "--name-only", "-z"],
        [
            "git",
            "-C",
            str(repo_root),
            "-c",
            "core.quotepath=false",
            "diff",
            "--cached",
            "--name-only",
            "-z",
        ],
        [
            "git",
            "-C",
            str(repo_root),
            "-c",
            "core.quotepath=false",
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
        ],
    ]
    if base_ref:
        commands.append(
            [
                "git",
                "-C",
                str(repo_root),
                "-c",
                "core.quotepath=false",
                "diff",
                "--name-only",
                "-z",
                base_ref,
            ]
        )
    else:
        head_check = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--verify", "HEAD"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if head_check.returncode == 0:
            commands.append(
                [
                    "git",
                    "-C",
                    str(repo_root),
                    "-c",
                    "core.quotepath=false",
                    "diff",
                    "--name-only",
                    "-z",
                    "HEAD",
                ]
            )

    for cmd in commands:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
            check=False,
        )
        if proc.returncode != 0:
            continue
        for raw in proc.stdout.decode("utf-8", errors="replace").split("\0"):
            norm = raw.strip().replace("\\", "/")
            while norm.startswith("./"):
                norm = norm[2:]
            if norm:
                changed.add(norm)
    return sorted(changed)


def _load_manifest_safe(paths: PipelinePaths) -> ManifestFile | None:
    if not paths.manifest_path.is_file():
        return None
    return load_manifest_file(paths.manifest_path)


def is_scene_unchanged(
    scene: SceneSpec,
    module: str,
    paths: PipelinePaths,
    manifest: ManifestFile | None = None,
) -> bool:
    """Return True iff *scene* input signature and non-protected assets match manifest."""
    loaded_manifest = manifest if manifest is not None else _load_manifest_safe(paths)
    if loaded_manifest is None:
        return False
    declared = scene.declared_assets()
    if not declared:
        return False
    current_sig = compute_scene_input_signature(scene, module, paths)
    for asset_rel in declared:
        entry = loaded_manifest.entries.get(asset_rel)
        if entry is None:
            return False
        if entry.protected:
            continue
        if entry.input_signature != current_sig:
            return False
        asset_path = paths.repo_root / asset_rel
        if not asset_path.is_file():
            return False
        if sha256_file(asset_path) != entry.sha256:
            return False
    return True


def should_skip_asset_write(dest: Path, candidate_bytes: bytes) -> bool:
    """Return True if *dest* already exists with identical byte content."""
    if not dest.is_file():
        return False
    return sha256_file(dest) == sha256_bytes(candidate_bytes)


def resolve_changed_scenes(
    paths: PipelinePaths,
    base_ref: str | None = None,
) -> list[str]:
    """Resolve affected ``scene_id``s via Git diff (if available) unioned with signature drift."""
    rep = inventory.build_inventory(paths)
    manifest = _load_manifest_safe(paths)

    scene_to_module: dict[str, str] = {}
    ordered_scenes: list[tuple[str, SceneSpec]] = []
    for sf in rep.scene_files:
        for scene in sf.scenes:
            scene_to_module[scene.id] = sf.module
            ordered_scenes.append((sf.module, scene))

    if not ordered_scenes:
        return []

    affected_ids: set[str] = set()

    # 1. Git diff blast-radius resolution (when inside a git worktree).
    git_changed = _git_changed_files(paths.repo_root.resolve(), base_ref=base_ref)
    if git_changed:
        global_hit = any(
            _matches_any_pattern(rel, GLOBAL_TRIGGER_PATTERNS) for rel in git_changed
        )
        if global_hit:
            affected_ids.update(scene.id for _, scene in ordered_scenes)
        else:
            affected_modules: set[str] = set()
            for mod_key, patterns in MODULE_TRIGGER_PATTERNS.items():
                if any(_matches_any_pattern(rel, patterns) for rel in git_changed):
                    affected_modules.add(mod_key)
            for mod_key, mod_spec in rep.dependency_map.modules.items():
                for sf_rel in mod_spec.scene_files:
                    if sf_rel in git_changed:
                        affected_modules.add(mod_key)
                for doc_dir in mod_spec.doc_dirs:
                    prefix = doc_dir.rstrip("/") + "/"
                    if any(rel.startswith(prefix) for rel in git_changed):
                        affected_modules.add(mod_key)
                for asset_dir in mod_spec.asset_dirs:
                    prefix = asset_dir.rstrip("/") + "/"
                    if any(rel.startswith(prefix) for rel in git_changed):
                        affected_modules.add(mod_key)
                if any(rel in mod_spec.doc_pages for rel in git_changed):
                    affected_modules.add(mod_key)

            git_changed_set = set(git_changed)
            for mod, scene in ordered_scenes:
                if mod in affected_modules:
                    affected_ids.add(scene.id)
                    continue
                if any(dp in git_changed_set for dp in scene.doc_pages):
                    affected_ids.add(scene.id)
                    continue
                if any(asset in git_changed_set for asset in scene.declared_assets()):
                    affected_ids.add(scene.id)

    # 2. Input signature & missing/modified asset comparison against manifest.json.
    #    Runs in BOTH Git and non-Git workspaces so `--changed` works reliably everywhere.
    for mod, scene in ordered_scenes:
        if scene.id in affected_ids:
            continue
        if not is_scene_unchanged(scene, mod, paths, manifest=manifest):
            affected_ids.add(scene.id)

    return [scene.id for _, scene in ordered_scenes if scene.id in affected_ids]

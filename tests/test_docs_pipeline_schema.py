"""Acceptance tests for docs pipeline schemas, partition inventory, privacy, and CLI setup."""

from __future__ import annotations

import json
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from check_layout import check_layout_paths  # noqa: E402
from check_repo_hygiene import SENSITIVE_PATTERNS  # noqa: E402
from docs_pipeline import PipelinePaths, cli, doctor, inventory, privacy, schema  # noqa: E402

# Synthetic strings assembled via concatenation so repo-hygiene self-scans stay clean.
SYNTHETIC_LINUX_PATH = "/ho" + "me/alice/projects/board.epro2"
SYNTHETIC_WIN_PATH = "C:\\Use" + "rs\\bob\\Documents\\board.epro2"
SYNTHETIC_MAC_PATH = "/Use" + "rs/carol/Desktop/board.epro2"
SYNTHETIC_IPV4 = "192.168." + "1.10"
SYNTHETIC_GH_TOKEN = "ghp" + "_AbCdEfGhIjKlMnOpQrStUvWxYz1234"
SYNTHETIC_INTERNAL_HOST = "build-runner." + "internal:8443"
SYNTHETIC_PRIVATE_HOST = "eda" + "server"
SYNTHETIC_FORBIDDEN_HTTP = "http_" + "bridge"
SYNTHETIC_FORBIDDEN_SOLVER = "dc_" + "ir"
SYNTHETIC_FORBIDDEN_PKG = "eprjphys." + "server"
SYNTHETIC_FORBIDDEN_FN = "solve_" + "dc_ir"


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def _build_test_png(extra_chunks: list[tuple[bytes, bytes]] | None = None) -> bytes:
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw_scanline = b"\x00\x11\x22\x33"
    idat = zlib.compress(raw_scanline)
    parts = [privacy.PNG_SIGNATURE, _png_chunk(b"IHDR", ihdr)]
    for ctype, payload in extra_chunks or []:
        parts.append(_png_chunk(ctype, payload))
    parts.append(_png_chunk(b"IDAT", idat))
    parts.append(_png_chunk(b"IEND", b""))
    return b"".join(parts)


def _minimal_scene_dict(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "physics_heatmap_layers",
        "title": "物理场热图与铜层切换",
        "chapter": "13.3",
        "doc_pages": ["docs/guide/physics/heatmap-and-layers.md"],
        "tier": "tier2-backend",
        "data_source": "real_solver:tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        "steps": [
            {"action": "open_panel"},
            {
                "action": "capture_screenshot",
                "name": "overview",
                "output": "docs/guide/assets/physics/heatmap-and-layers.png",
                "alt": "热图视口与铜层切换",
            },
        ],
    }
    data.update(overrides)
    return data


# ---------------------------------------------------------------------------
# 1. YAML Scene, Manifest & Map Schema Validation
# ---------------------------------------------------------------------------


def test_scene_file_load_and_declared_assets(tmp_path: Path) -> None:
    scene_yaml = tmp_path / "physics.yaml"
    payload = {
        "schema_version": 1,
        "module": "physics",
        "default_tier": "tier2-backend",
        "scenes": [
            {
                **_minimal_scene_dict(),
                "steps": [
                    {"action": "open_panel"},
                    {
                        "action": "capture_screenshot",
                        "output": "docs/guide/assets/physics/heatmap-and-layers.png",
                    },
                    {
                        "action": "capture_screenshot",
                        "output": "docs/guide/assets/physics/heatmap-and-layers.png",
                    },
                    {
                        "action": "capture_screenshot",
                        "output": "docs/guide/assets/physics/heatmap-and-layers-step.png",
                    },
                ],
                "video": {
                    "id": "physics_flow_video",
                    "enabled": True,
                    "fps": 15,
                    "min_duration_s": 5.0,
                    "max_duration_s": 15.0,
                    "formats": ["webm", "mp4"],
                    "poster_output": "docs/guide/assets/physics/flow-poster.png",
                    "output_base": "docs/guide/assets/physics/flow",
                },
            },
            {
                **_minimal_scene_dict(id="physics_disabled_video"),
                "video": {
                    "id": "disabled_vid",
                    "enabled": False,
                    "formats": ["webm"],
                    "poster_output": "docs/guide/assets/physics/unused-poster.png",
                    "output_base": "docs/guide/assets/physics/unused",
                },
            },
        ],
    }
    scene_yaml.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")

    loaded = schema.load_scene_file(scene_yaml)
    assert loaded.module == "physics"
    assert len(loaded.scenes) == 2
    assert loaded.scenes[0].declared_assets() == [
        "docs/guide/assets/physics/heatmap-and-layers.png",
        "docs/guide/assets/physics/heatmap-and-layers-step.png",
        "docs/guide/assets/physics/flow-poster.png",
        "docs/guide/assets/physics/flow.webm",
        "docs/guide/assets/physics/flow.mp4",
    ]
    assert loaded.scenes[1].declared_assets() == [
        "docs/guide/assets/physics/heatmap-and-layers.png"
    ]


def test_empty_scene_yaml_raises(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.yaml"
    empty_file.write_text("# comment only\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Empty scene YAML"):
        schema.load_scene_file(empty_file)


@pytest.mark.parametrize(
    ("model_cls", "kwargs"),
    [
        (schema.SceneFile, {"module": "physics", "unknown_field": 1}),
        (schema.SceneSpec, _minimal_scene_dict(unexpected=True)),
        (schema.StepSpec, {"action": "open_panel", "extra_opt": "bad"}),
        (
            schema.VideoSpec,
            {
                "id": "vid",
                "poster_output": "docs/guide/assets/physics/p.png",
                "output_base": "docs/guide/assets/physics/v",
                "extra_opt": 1,
            },
        ),
        (schema.AnnotationSpec, {"target": "#a", "label": "①", "extra": 1}),
        (schema.ViewportSpec, {"width": 1440, "height": 900, "extra": 1}),
    ],
)
def test_schema_forbids_extra_fields(model_cls: type[Any], kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model_cls.model_validate(kwargs)


@pytest.mark.parametrize(
    ("scene_id", "expected_valid"),
    [
        ("physics_heatmap_layers", True),
        ("a1-b_2", True),
        ("0_numeric_prefix", True),
        ("Physics_Upper", False),
        ("-leading-dash", False),
        ("_leading_underscore", False),
        ("bad/slash", False),
        ("bad space", False),
        ("", False),
    ],
)
def test_safe_scene_id_regex(scene_id: str, expected_valid: bool) -> None:
    raw = _minimal_scene_dict(id=scene_id)
    if expected_valid:
        spec = schema.SceneSpec.model_validate(raw)
        assert spec.id == scene_id
    else:
        with pytest.raises(ValidationError):
            schema.SceneSpec.model_validate(raw)


@pytest.mark.parametrize(
    ("field_target", "bad_value"),
    [
        ("data_source", "real_solver:tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2"),
        ("data_source", "来自实算结果"),
        ("data_source", "真实求解输出"),
        ("data_source", "真实 EDA 截图"),
        ("data_source", "jlc_eda_pro:4.1.0"),
        ("step_alt", "实算热图结果"),
        ("step_alt", "真实求解电压降"),
        ("video_caption", "real_solver 演示视频"),
        ("video_caption", "真实 EDA 操作录屏"),
    ],
)
def test_tier1_fixture_rejects_real_solver_misrepresentation(
    field_target: str, bad_value: str
) -> None:
    raw = _minimal_scene_dict(
        tier="tier1-fixture",
        data_source="fixture:tests/fixtures/public/tutorial_demo/tier1_fixtures.json",
    )
    if field_target == "data_source":
        raw["data_source"] = bad_value
    elif field_target == "step_alt":
        raw["steps"][1]["alt"] = bad_value
    elif field_target == "video_caption":
        raw["video"] = {
            "id": "v1",
            "poster_output": "docs/guide/assets/physics/p.png",
            "output_base": "docs/guide/assets/physics/v",
            "caption": bad_value,
        }

    with pytest.raises(ValidationError):
        schema.SceneSpec.model_validate(raw)


def test_manifest_entry_tier1_rejection_and_roundtrip(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        schema.ManifestEntry.model_validate(
            {
                "asset_path": "docs/guide/assets/physics/demo.png",
                "tier": "tier1-fixture",
                "data_source": "真实求解:demo",
                "sha256": "a" * 64,
                "timestamp": "2026-12-30T00:00:00Z",
            }
        )

    entry = schema.ManifestEntry(
        asset_path="docs/guide/assets/physics/demo.png",
        scene_id="physics_heatmap_layers",
        doc_pages=["docs/guide/physics/heatmap-and-layers.md"],
        tier="tier2-backend",
        data_source="real_solver:tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        sha256="b" * 64,
        width=1440,
        height=900,
        bytes=12345,
        timestamp="2026-12-30T00:00:00Z",
    )
    manifest = schema.ManifestFile(
        generated_at="2026-12-30T00:00:00Z",
        entries={entry.asset_path: entry},
    )
    out_path = tmp_path / "manifest.json"
    schema.save_manifest_file(out_path, manifest)
    reloaded = schema.load_manifest_file(out_path)
    assert reloaded == manifest

    with pytest.raises(ValidationError):
        schema.ManifestFile.model_validate(
            {
                "generated_at": "2026-12-30T00:00:00Z",
                "entries": {"docs/guide/assets/physics/other.png": entry.model_dump()},
            }
        )


def test_scene_duplicate_ids_and_path_guards() -> None:
    with pytest.raises(ValidationError):
        schema.SceneFile.model_validate(
            {
                "module": "physics",
                "scenes": [_minimal_scene_dict(), _minimal_scene_dict()],
            }
        )
    with pytest.raises(ValidationError):
        schema.StepSpec.model_validate(
            {"action": "capture_screenshot", "output": "docs/other/out.png"}
        )
    with pytest.raises(ValidationError):
        schema.SceneSpec.model_validate(
            _minimal_scene_dict(doc_pages=["docs/feature-catalog.md"])
        )
    with pytest.raises(ValidationError):
        schema.VideoSpec.model_validate(
            {
                "id": "bad_vid",
                "min_duration_s": 15.0,
                "max_duration_s": 5.0,
                "poster_output": "docs/guide/assets/physics/p.png",
                "output_base": "docs/guide/assets/physics/v",
            }
        )
    with pytest.raises(ValidationError):
        schema.NonAutomatableFile.model_validate(
            {
                "entries": [
                    {
                        "id": "dup",
                        "category": "text-only",
                        "reason": "text",
                        "next_step": "verify",
                    },
                    {
                        "id": "dup",
                        "category": "text-only",
                        "reason": "text",
                        "next_step": "verify",
                    },
                ]
            }
        )


# ---------------------------------------------------------------------------
# 2. Inventory & 100% Partition Coverage
# ---------------------------------------------------------------------------


def test_parse_readme_chapters_clean_and_error_cases(tmp_path: Path) -> None:
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=tmp_path / "local")
    chapters = inventory.parse_readme_chapters(paths.guide_readme_path)
    assert len(chapters) >= 170
    assert chapters[0].chapter_index == 1
    assert chapters[-1].chapter_index == 35
    for ch in chapters:
        assert ch.doc_page.startswith("docs/guide/")
        assert ch.doc_page.endswith(".md")
        assert (REPO_ROOT / ch.doc_page).is_file(), f"Missing chapter file: {ch.doc_page}"

    bad_missing_heading = tmp_path / "README_no_nav.md"
    bad_missing_heading.write_text("# Guide\n", encoding="utf-8")
    with pytest.raises(ValueError, match="板块导航"):
        inventory.parse_readme_chapters(bad_missing_heading)

    bad_gap = tmp_path / "README_gap.md"
    bad_gap.write_text(
        "## 板块导航\n\n### 第一章\n- [1.1 A](/ch1/a)\n- [1.3 B](/ch1/b)\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="numbering gap"):
        inventory.parse_readme_chapters(bad_gap)


def test_inventory_full_partition_coverage(tmp_path: Path) -> None:
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=tmp_path / "local")
    rep = inventory.build_inventory(paths)

    inventory.assert_full_coverage(rep, require_zero_pending=False)
    assert rep.uncovered_pages == []
    assert rep.uncovered_assets == []
    assert rep.asset_conflicts == {}
    assert rep.docs_scan.broken_asset_refs == {}
    assert len(rep.docs_scan.tracked_pages) >= len(rep.docs_scan.chapters) >= 170
    assert len(rep.docs_scan.referenced_assets) >= 350

    if rep.pending_pages or rep.pending_assets:
        with pytest.raises(inventory.InventoryCoverageError, match="Pending automation"):
            inventory.assert_full_coverage(rep, require_zero_pending=True)


def test_inventory_detects_uncovered_and_conflicting_entries(tmp_path: Path) -> None:
    guide = tmp_path / "docs" / "guide"
    assets = guide / "assets" / "demo"
    scenes_dir = tmp_path / "docs" / "pipeline" / "scenes"
    (guide / "demo").mkdir(parents=True)
    assets.mkdir(parents=True)
    scenes_dir.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")

    (guide / "README.md").write_text(
        "## 板块导航\n\n### Demo\n- [1.1 One](/demo/one)\n- [1.2 Two](/demo/two)\n",
        encoding="utf-8",
    )
    (guide / "demo" / "one.md").write_text(
        "# One\n![one](../assets/demo/one.png)\n", encoding="utf-8"
    )
    (guide / "demo" / "two.md").write_text(
        "# Two\n![two](../assets/demo/two.png)\n", encoding="utf-8"
    )
    png_bytes = _build_test_png()
    (assets / "one.png").write_bytes(png_bytes)
    (assets / "two.png").write_bytes(png_bytes)

    (tmp_path / "docs" / "pipeline" / "dependency_map.json").write_text(
        json.dumps({"schema_version": 1, "modules": {}}, indent=2),
        encoding="utf-8",
    )
    (scenes_dir / "demo.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "module": "demo",
                "scenes": [
                    {
                        "id": "demo_one",
                        "title": "One",
                        "doc_pages": ["docs/guide/demo/one.md"],
                        "tier": "tier1-fixture",
                        "data_source": "fixture:demo.json",
                        "steps": [
                            {"action": "open_panel"},
                            {
                                "action": "capture_screenshot",
                                "output": "docs/guide/assets/demo/one.png",
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    non_auto_path = tmp_path / "docs" / "pipeline" / "non_automatable.json"
    non_auto_path.write_text(
        json.dumps({"schema_version": 1, "entries": []}, indent=2), encoding="utf-8"
    )

    paths = PipelinePaths.from_repo_root(tmp_path, local_dir=tmp_path / "local")
    rep_uncovered = inventory.build_inventory(paths)
    assert rep_uncovered.uncovered_pages == ["docs/guide/demo/two.md"]
    assert rep_uncovered.uncovered_assets == ["docs/guide/assets/demo/two.png"]
    with pytest.raises(inventory.InventoryCoverageError, match="Uncovered tutorial pages"):
        inventory.assert_full_coverage(rep_uncovered)

    # Create conflict: non_automatable tier3-host also claims one.png
    non_auto_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "id": "two_host",
                        "category": "tier3-host",
                        "doc_page": "docs/guide/demo/two.md",
                        "assets": [
                            "docs/guide/assets/demo/two.png",
                            "docs/guide/assets/demo/one.png",
                        ],
                        "reason": "host only",
                        "next_step": "run tier3",
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    rep_conflict = inventory.build_inventory(paths)
    assert "docs/guide/assets/demo/one.png" in rep_conflict.asset_conflicts
    with pytest.raises(inventory.InventoryCoverageError, match="Conflicting asset ownership"):
        inventory.assert_full_coverage(rep_conflict)

    # Fix conflict -> 100% partition coverage passes
    non_auto_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "id": "two_host",
                        "category": "tier3-host",
                        "doc_page": "docs/guide/demo/two.md",
                        "assets": ["docs/guide/assets/demo/two.png"],
                        "reason": "host only",
                        "next_step": "run tier3",
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    rep_clean = inventory.build_inventory(paths)
    inventory.assert_full_coverage(rep_clean, require_zero_pending=True)


# ---------------------------------------------------------------------------
# 3. dependency_map.json, non_automatable.json & Zero Public-Sync Leaks
# ---------------------------------------------------------------------------


def test_dependency_map_and_non_automatable_integrity(tmp_path: Path) -> None:
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=tmp_path / "local")
    dep_map = schema.load_dependency_map(paths.dependency_map_path)
    non_auto = schema.load_non_automatable(paths.non_automatable_path)

    assert dep_map.schema_version == 1
    assert dep_map.global_trigger_groups
    for required_mod in ("physics", "gnd-return", "filter-esd", "topology"):
        assert required_mod in dep_map.modules

    mapped_chapters: set[str] = set()
    for mod in dep_map.modules.values():
        mapped_chapters.update(mod.chapters)
    assert mapped_chapters == {str(i) for i in range(1, 36)}

    assert non_auto.schema_version == 1
    assert len(non_auto.entries) > 0
    for entry in non_auto.entries:
        if entry.target_module is not None:
            assert entry.target_module in dep_map.modules
        if entry.doc_page is not None:
            assert (REPO_ROOT / entry.doc_page).is_file(), f"Missing {entry.doc_page}"
        for asset in entry.assets:
            assert (REPO_ROOT / asset).is_file(), f"Missing {asset}"


def test_docs_pipeline_has_zero_forbidden_or_sensitive_leaks(tmp_path: Path) -> None:
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=tmp_path / "local")
    findings = privacy.scan_directory(paths.pipeline_dir, check_forbidden_docs=True)
    assert findings == [], f"Privacy findings in docs/pipeline: {findings}"

    pipeline_files = [p for p in sorted(paths.pipeline_dir.rglob("*")) if p.is_file()]
    assert pipeline_files
    for file_path in pipeline_files:
        text = file_path.read_text(encoding="utf-8")
        rel = file_path.relative_to(REPO_ROOT).as_posix()
        for label, pattern in SENSITIVE_PATTERNS:
            assert not pattern.search(text), f"{rel} matched SENSITIVE_PATTERNS[{label}]"


# ---------------------------------------------------------------------------
# 4. privacy.py Unit Tests & tutorial_demo Cleanliness
# ---------------------------------------------------------------------------


def test_png_chunk_parser_and_privacy_scanner(tmp_path: Path) -> None:
    itxt_plain = b"Description\x00\x00\x00en\x00\x00" + f"path={SYNTHETIC_WIN_PATH}".encode()
    itxt_comp = (
        b"SecretHost\x00\x01\x00en\x00\x00"
        + zlib.compress(f"endpoint={SYNTHETIC_IPV4}".encode())
    )
    ztxt_comp = b"Token\x00\x00" + zlib.compress(f"tok={SYNTHETIC_GH_TOKEN}".encode("latin-1"))
    text_plain = b"Source\x00" + SYNTHETIC_LINUX_PATH.encode("latin-1")

    dirty_png = tmp_path / "dirty.png"
    dirty_png.write_bytes(
        _build_test_png(
            [
                (b"tEXt", text_plain),
                (b"zTXt", ztxt_comp),
                (b"iTXt", itxt_plain),
                (b"iTXt", itxt_comp),
            ]
        )
    )

    info = privacy.parse_png_info(dirty_png)
    assert info["width"] == 1
    assert info["height"] == 1
    assert set(info["chunks"]) >= {"IHDR", "tEXt", "zTXt", "iTXt", "IDAT", "IEND"}

    findings = privacy.scan_png(dirty_png)
    rules = {f.rule for f in findings}
    assert {
        "local_linux_user_path",
        "local_windows_user_path",
        "private_ipv4_192_168",
        "api_token",
    } <= rules

    clean_png = tmp_path / "clean.png"
    clean_png.write_bytes(_build_test_png([(b"tEXt", b"Software\x00EprjPhys Docs Pipeline")]))
    assert privacy.scan_png(clean_png) == []

    bad_png = tmp_path / "not_a_png.png"
    bad_png.write_bytes(b"NOTPNG")
    with pytest.raises(ValueError, match="Invalid PNG"):
        privacy.parse_png_info(bad_png)


@pytest.mark.parametrize(
    ("injected_text", "expected_rule", "check_docs"),
    [
        (SYNTHETIC_LINUX_PATH, "local_linux_user_path", False),
        (SYNTHETIC_WIN_PATH, "local_windows_user_path", False),
        (SYNTHETIC_MAC_PATH, "local_macos_user_path", False),
        (f"host={SYNTHETIC_IPV4}", "private_ipv4_192_168", False),
        (f"url=https://{SYNTHETIC_INTERNAL_HOST}", "internal_hostname", False),
        (f"token={SYNTHETIC_GH_TOKEN}", "api_token", False),
        (f"remote={SYNTHETIC_PRIVATE_HOST}", "private_remote_host", False),
        (f"module={SYNTHETIC_FORBIDDEN_HTTP}", "http_bridge", True),
        (f"solver={SYNTHETIC_FORBIDDEN_SOLVER}", "dc_ir", True),
        (f"pkg={SYNTHETIC_FORBIDDEN_PKG}", "private_eprjphys_pkg", True),
        (f"fn={SYNTHETIC_FORBIDDEN_FN}", "private_solver_fn", True),
    ],
)
def test_scan_text_and_dom_snapshot_detections(
    injected_text: str, expected_rule: str, check_docs: bool
) -> None:
    text_findings = privacy.scan_text(injected_text, check_forbidden_docs=check_docs)
    assert any(f.rule == expected_rule for f in text_findings), text_findings

    if not check_docs:
        dom_findings = privacy.scan_dom_snapshot(["Clean label", injected_text])
        assert any(f.rule == expected_rule for f in dom_findings), dom_findings


def test_scan_text_extra_username_detection() -> None:
    findings = privacy.scan_text(
        "Project owner: alice_dev",
        extra_usernames=("alice_dev",),
    )
    assert any(f.rule == "local_os_username" for f in findings)
    assert privacy.scan_text("Clean DAPLINK_SANITIZED_DEMO board") == []


def test_tutorial_demo_fixtures_have_zero_privacy_findings(tmp_path: Path) -> None:
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=tmp_path / "local")
    assert paths.tutorial_demo_dir.is_dir()
    assert privacy.scan_directory(paths.tutorial_demo_dir) == []

    for yaml_or_json in ("power-intent.yaml", "tier1_fixtures.json"):
        raw = (paths.tutorial_demo_dir / yaml_or_json).read_text(encoding="utf-8")
        for label, pattern in SENSITIVE_PATTERNS:
            assert not pattern.search(raw), f"{yaml_or_json} matched {label}"

    for epro_name in ("daplink_sanitized.epro2", "daplink_sanitized_v2.epro2"):
        epro_path = paths.tutorial_demo_dir / epro_name
        assert epro_path.is_file()
        with zipfile.ZipFile(epro_path) as zf:
            for member in zf.namelist():
                if member.endswith("/"):
                    continue
                content = zf.read(member).decode("utf-8", errors="ignore")
                findings = privacy.scan_text(content, source=f"{epro_name}:{member}")
                assert findings == [], f"Privacy findings in {epro_name}:{member}: {findings}"


# ---------------------------------------------------------------------------
# 5. doctor & init CLI + Layout Guard Verification
# ---------------------------------------------------------------------------


def test_doctor_and_init_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    local_dir = tmp_path / "pipeline_local"
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=local_dir)
    direct_doc = doctor.run_doctor(paths, probe_browser=False)
    assert direct_doc["ok"] is True

    rc_doc = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "doctor",
            "--no-probe-browser",
            "--json",
        ]
    )
    doc_payload = json.loads(capsys.readouterr().out)
    assert rc_doc == 0
    assert doc_payload["ok"] is True
    assert doc_payload["local_dir"] == str(local_dir.resolve())
    check_names = {c["name"] for c in doc_payload["checks"]}
    assert {
        "python",
        "python_packages",
        "playwright_chrome",
        "ffmpeg",
        "node_vitepress",
        "iframe_build",
    } <= check_names

    rc_init1 = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "init",
            "--json",
        ]
    )
    init1_payload = json.loads(capsys.readouterr().out)
    assert rc_init1 == 0
    assert init1_payload["ok"] is True
    assert Path(init1_payload["iframe_html"]).is_file()
    for subdir in ("staging", "diagnostics", "reports", "cache", "raw"):
        assert (local_dir / subdir).is_dir()

    # Second init run is idempotent
    rc_init2 = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "init",
            "--json",
        ]
    )
    init2_payload = json.loads(capsys.readouterr().out)
    assert rc_init2 == 0
    assert init2_payload["created_dirs"] == []

    # report, run --plan, and verify baseline
    rc_rep = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "report",
            "--json",
        ]
    )
    rep_payload = json.loads(capsys.readouterr().out)
    assert rc_rep == 0
    assert rep_payload["ok"] is True
    assert rep_payload["privacy_findings"] == []

    rc_plan = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "run",
            "--plan",
            "--json",
        ]
    )
    plan_payload = json.loads(capsys.readouterr().out)
    assert rc_plan == 0
    assert plan_payload["mode"] == "plan"

    rc_verify = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "verify",
            "--json",
        ]
    )
    verify_payload = json.loads(capsys.readouterr().out)
    assert rc_verify == 0
    assert verify_payload["ok"] is True


def test_test_file_passes_layout_guard() -> None:
    report = check_layout_paths(REPO_ROOT, ["tests/test_docs_pipeline_schema.py"])
    assert report["ok"] is True, report
    assert report["violations"] == []

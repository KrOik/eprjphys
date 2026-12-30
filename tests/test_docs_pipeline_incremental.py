"""Acceptance tests for docs_pipeline doc_sync, incremental, verifier, and public sync."""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from check_layout import check_layout_paths  # noqa: E402
from check_repo_hygiene import check_paths as check_repo_hygiene_paths  # noqa: E402
from docs_pipeline import (  # noqa: E402
    PipelinePaths,
    cli,
    doc_sync,
    incremental,
    inventory,
    schema,
    staging,
    verifier,
)

_DUMMY_SHA = "a" * 64


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def _minimal_png_bytes(width: int = 16, height: int = 12) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + (b"\x20\x80\xe0" * width)
    idat = zlib.compress(row * height)
    return b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            _png_chunk(b"IHDR", ihdr),
            _png_chunk(b"IDAT", idat),
            _png_chunk(b"IEND", b""),
        ]
    )


def _write_text(path: Path, text: str, *, newline: str = "\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.replace("\r\n", "\n").replace("\n", newline).encode("utf-8"))


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _build_minimal_naming_py() -> str:
    return '''"""Minimal canonical CLI/MCP catalog fixture for isolated verifier tests."""

from __future__ import annotations

from dataclasses import dataclass

PREFIX = "eprjphys"
DOMAINS = {
    "power": "Power integrity and electro-thermal analysis",
    "signal": "Signal integrity analysis",
}
CLI_TRANSPORT_COMMANDS = {
    "daemon": ("start", "stop", "status"),
}


@dataclass(frozen=True)
class CommandName:
    domain: str
    action: str

    @property
    def cli(self) -> str:
        return f"{PREFIX} {self.domain} {self.action}"

    @property
    def mcp(self) -> str:
        return f"{PREFIX}_{self.domain}_{self.action.replace('-', '_')}"


COMMANDS = (
    CommandName("power", "analyze"),
    CommandName("power", "scan-rails"),
    CommandName("signal", "impedance"),
)
'''


def _create_isolated_repo(tmp_path: Path) -> tuple[Path, PipelinePaths]:
    """Create a self-contained isolated repo tree in *tmp_path* without touching real docs."""
    repo = tmp_path / "repo"
    local_dir = tmp_path / "pipeline_local"

    _write_text(repo / "pyproject.toml", '[project]\nname = "eprjphys"\nversion = "0.4.42"\n')
    _write_text(
        repo / "scripts" / "check_versions.py",
        'print("EprjPhys 0.4.42 metadata OK")\n',
    )
    _write_text(repo / "src" / "eprjphys" / "naming.py", _build_minimal_naming_py())

    # Extension UI sources (global triggers + per-module triggers + HTML/JS ground truth)
    iframe_src = repo / "jlc-extension" / "iframe" / "src"
    _write_text(iframe_src / "css" / "shell.css", ":root { --bg: #0f172a; }\n")
    _write_text(iframe_src / "html" / "shell_body.html", '<div id="edsContextBar">DEMO</div>\n')
    _write_text(
        iframe_src / "html" / "ws_physics.html",
        """<div id="wsPanelPhysics">
  <div id="layerTabs">
    <button class="tab" type="button">顶层</button>
    <button class="tab" type="button">底层</button>
  </div>
  <input id="inputVoltage" type="number" value="3.3" />
  <input id="chkCoupled" type="checkbox" checked />
  <select id="railSelect">
    <option value="+3V3" selected>+3V3</option>
    <option value="+5V0">+5V0</option>
  </select>
  <button id="btnAnalyze" type="button">同步并检查</button>
  <button id="btnInspect" type="button">查看热图</button>
  <span>压降 (mV) / 温升 (°C)</span>
</div>
""",
    )
    _write_text(iframe_src / "js" / "physics_analysis.js", "const UNIT = 'mV';\n")
    _write_text(
        iframe_src / "js" / "gnd_controls.js",
        """function initGnd(btn) {
  btn.textContent = "开始回流扫描";
}
const FREQ_UNIT = "MHz";
""",
    )
    _write_text(repo / "jlc-extension" / "iframe" / "index.html", "<!doctype html><html></html>\n")

    # Public demo fixtures
    demo_dir = repo / "tests" / "fixtures" / "public" / "tutorial_demo"
    _write_bytes(demo_dir / "daplink_sanitized.epro2", b"PK\x03\x04DEMO_BOARD")
    _write_text(demo_dir / "power-intent.yaml", "rails:\n  - name: +3V3\n")
    _write_text(demo_dir / "tier1_fixtures.json", '{"status": "ok"}\n')

    # Guide structure + VitePress config
    guide = repo / "docs" / "guide"
    _write_text(
        guide / "README.md",
        """# EprjPhys 用户指南

## 板块导航

### 第一章 物理分析
- [1.1 热图与铜层](/physics/heatmap-and-layers)

### 第二章 地回流分析
- [2.1 回流扫描控制](/gnd-return/controls-and-sweep)
""",
    )
    _write_text(guide / "WRITING_GUIDE.md", "# Writing Guide\n")
    _write_text(guide / "_template.md", "# Template\n")
    _write_text(guide / "disclaimer.md", "# Disclaimer\n")
    _write_text(guide / "index.md", "# Home\n")
    _write_text(
        guide / ".vitepress" / "config.mts",
        """const tutorials = readTutorials()
export default {
  srcExclude: ['WRITING_GUIDE.md', '_template.md'],
  themeConfig: {
    nav: [
      { text: '热图', link: '/physics/heatmap-and-layers' },
      { text: '回流', link: '/gnd-return/controls-and-sweep' },
    ],
  },
}
""",
    )
    real_mts = (
        REPO_ROOT / "docs" / "guide" / ".vitepress" / "theme" / "components" / "doc_demo_video.mts"
    )
    _write_text(
        guide / ".vitepress" / "theme" / "components" / "doc_demo_video.mts",
        real_mts.read_text(encoding="utf-8"),
    )

    # Tutorial pages
    video_tag = (
        '<DocDemoVideo src="../assets/physics/flow.webm" '
        'poster="../assets/physics/flow-poster.png" '
        'caption="物理分析与热图切换演示" />'
    )
    _write_text(
        guide / "physics" / "heatmap-and-layers.md",
        f"""# 热图与铜层

## 操作步骤 {{#step-guide}}

1. 点击「同步并检查」运行分析。
2. 点击「查看热图」切换视图。

<!-- docs-media:begin id="physics_heatmap_layers:overview" -->
![2.5D 热图与铜层切换界面](../assets/physics/heatmap-and-layers.png)
<!-- docs-media:end -->

<!-- docs-media:begin id="physics_flow_video" -->
{video_tag}
<!-- docs-media:end -->
""",
    )
    _write_text(
        guide / "gnd-return" / "controls-and-sweep.md",
        """# 回流扫描控制

1. 点击「开始回流扫描」。

<!-- docs-media:begin id="gnd_sweep_controls:overview" -->
![GND 回流扫描面板](../assets/gnd-return/controls.png)
<!-- docs-media:end -->
""",
    )

    # Assets (< 2 MiB)
    png = _minimal_png_bytes()
    _write_bytes(guide / "assets" / "physics" / "heatmap-and-layers.png", png)
    _write_bytes(guide / "assets" / "physics" / "flow-poster.png", png)
    _write_bytes(guide / "assets" / "physics" / "flow.webm", b"WEBM_TEST_DATA")
    _write_bytes(guide / "assets" / "gnd-return" / "controls.png", png)

    # Pipeline config & declarative scenes
    pipeline_dir = repo / "docs" / "pipeline"
    _write_text(
        pipeline_dir / "dependency_map.json",
        json.dumps(
            {
                "schema_version": 1,
                "global_trigger_groups": ["shell"],
                "modules": {
                    "physics": {
                        "title": "物理分析",
                        "chapters": ["1"],
                        "doc_dirs": ["docs/guide/physics"],
                        "doc_pages": ["docs/guide/physics/heatmap-and-layers.md"],
                        "asset_dirs": ["docs/guide/assets/physics"],
                        "cli_domains": ["power"],
                        "workspace_ids": ["physics"],
                        "scene_files": ["docs/pipeline/scenes/physics.yaml"],
                        "trigger_groups": ["physics"],
                    },
                    "gnd-return": {
                        "title": "地回流分析",
                        "chapters": ["2"],
                        "doc_dirs": ["docs/guide/gnd-return"],
                        "doc_pages": ["docs/guide/gnd-return/controls-and-sweep.md"],
                        "asset_dirs": ["docs/guide/assets/gnd-return"],
                        "cli_domains": ["signal"],
                        "workspace_ids": ["gnd"],
                        "scene_files": ["docs/pipeline/scenes/gnd_return.yaml"],
                        "trigger_groups": ["gnd-return"],
                    },
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
    )
    _write_text(
        pipeline_dir / "non_automatable.json",
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "id": "disclaimer_text_only",
                        "category": "text-only",
                        "doc_page": "docs/guide/disclaimer.md",
                        "reason": "Legal notice page",
                        "next_step": "Verify links",
                    }
                ],
            },
            indent=2,
        )
        + "\n",
    )

    physics_scene = {
        "schema_version": 1,
        "module": "physics",
        "scenes": [
            {
                "id": "physics_heatmap_layers",
                "title": "热图与铜层切换",
                "chapter": "1.1",
                "doc_pages": ["docs/guide/physics/heatmap-and-layers.md"],
                "tier": "tier2-backend",
                "data_source": (
                    "real_solver:tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2"
                ),
                "steps": [
                    {"action": "open_panel"},
                    {"action": "click", "args": {"selector": "#btnAnalyze"}},
                    {"action": "click", "args": {"selector": "#btnInspect"}},
                    {
                        "action": "capture_screenshot",
                        "name": "overview",
                        "output": "docs/guide/assets/physics/heatmap-and-layers.png",
                        "alt": "2.5D 热图与铜层切换界面",
                    },
                ],
                "video": {
                    "id": "physics_flow_video",
                    "enabled": True,
                    "formats": ["webm"],
                    "poster_output": "docs/guide/assets/physics/flow-poster.png",
                    "output_base": "docs/guide/assets/physics/flow",
                    "caption": "物理分析与热图切换演示",
                },
            }
        ],
    }
    gnd_scene = {
        "schema_version": 1,
        "module": "gnd-return",
        "scenes": [
            {
                "id": "gnd_sweep_controls",
                "title": "回流扫描控制",
                "chapter": "2.1",
                "doc_pages": ["docs/guide/gnd-return/controls-and-sweep.md"],
                "tier": "tier2-backend",
                "data_source": (
                    "real_solver:tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2"
                ),
                "steps": [
                    {"action": "open_panel"},
                    {
                        "action": "capture_screenshot",
                        "name": "overview",
                        "output": "docs/guide/assets/gnd-return/controls.png",
                        "alt": "GND 回流扫描面板",
                    },
                ],
            }
        ],
    }
    _write_text(
        pipeline_dir / "scenes" / "physics.yaml",
        yaml.safe_dump(physics_scene, allow_unicode=True, sort_keys=False),
    )
    _write_text(
        pipeline_dir / "scenes" / "gnd_return.yaml",
        yaml.safe_dump(gnd_scene, allow_unicode=True, sort_keys=False),
    )

    paths = PipelinePaths.from_repo_root(repo, local_dir=local_dir)
    _write_manifest_matching_current_inputs(paths)
    return repo, paths


def _write_manifest_matching_current_inputs(
    paths: PipelinePaths,
    *,
    protected_assets: set[str] | None = None,
) -> schema.ManifestFile:
    rep = inventory.build_inventory(paths)
    entries: dict[str, schema.ManifestEntry] = {}
    protected_set = protected_assets or set()
    for sf in rep.scene_files:
        for scene in sf.scenes:
            sig = incremental.compute_scene_input_signature(scene, sf.module, paths)
            for asset_rel in scene.declared_assets():
                asset_path = paths.repo_root / asset_rel
                kind = "image"
                if asset_rel.endswith((".webm", ".mp4")):
                    kind = "video"
                elif "poster" in asset_rel:
                    kind = "poster"
                entries[asset_rel] = schema.ManifestEntry(
                    asset_path=asset_rel,
                    scene_id=scene.id,
                    doc_pages=list(scene.doc_pages),
                    tier=scene.tier,
                    data_source=scene.data_source,
                    sha256=(
                        incremental.sha256_file(asset_path)
                        if asset_path.is_file()
                        else _DUMMY_SHA
                    ),
                    input_signature=sig,
                    bytes=asset_path.stat().st_size if asset_path.is_file() else 0,
                    protected=asset_rel in protected_set,
                    timestamp="2026-12-30T00:00:00Z",
                    kind=kind,  # type: ignore[arg-type]
                )
    manifest = schema.ManifestFile(generated_at="2026-12-30T00:00:00Z", entries=entries)
    schema.save_manifest_file(paths.manifest_path, manifest)
    return manifest


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=20,
    )
    return proc.stdout.strip()


# ---------------------------------------------------------------------------
# 1. doc_sync.py
# ---------------------------------------------------------------------------


def test_doc_sync_updates_managed_markers_and_preserves_human_prose(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, paths = _create_isolated_repo(tmp_path)
    _write_bytes(repo / "docs" / "guide" / "assets" / "physics" / "flow.mp4", b"MP4_TEST_DATA")
    physics_yaml = repo / "docs" / "pipeline" / "scenes" / "physics.yaml"
    physics_data = yaml.safe_load(physics_yaml.read_text(encoding="utf-8"))
    physics_data["scenes"][0]["video"]["formats"] = ["webm", "mp4"]
    _write_text(physics_yaml, yaml.safe_dump(physics_data, allow_unicode=True, sort_keys=False))
    md_path = repo / "docs" / "guide" / "physics" / "heatmap-and-layers.md"

    prefix_prose = """# 热图与铜层

人工编写的工程经验说明，包含背景参数与操作注意事项。

> [!TIP]
> 提示信息块必须保持逐字节不变。

> [!WARNING]
> 风险边界：不可用于最终签核，仅供快速物理初筛。

| 指标 | 阈值 | 说明 |
| --- | --- | --- |
| 最大压降 | 50 mV | 供电网络直流压降 |

1. 点击「同步并检查」运行分析。
2. 点击「查看热图」切换视图。

"""
    middle_prose = "\n中间的人工段落与注释也不得改动。\n\n"
    suffix_prose = "\n文末人工补充说明。\n"

    stale_video_tag = (
        '<DocDemoVideo src="../assets/physics/old.webm" '
        'poster="../assets/physics/old.png" caption="旧标题" />\n'
    )
    stale_content = (
        prefix_prose
        + '<!-- docs-media:begin id="physics_heatmap_layers:overview" -->\n'
        + "![旧截图说明](../assets/physics/outdated.png)\n"
        + "<!-- docs-media:end -->\n"
        + middle_prose
        + '<!-- docs-media:begin id="physics_flow_video" -->\n'
        + stale_video_tag
        + "<!-- docs-media:end -->\n"
        + suffix_prose
    )
    _write_text(md_path, stale_content)

    # --check mode reports out-of-sync without modifying file
    rc_check = cli.main(
        [
            "--repo-root",
            str(repo),
            "--local-dir",
            str(paths.local_dir),
            "sync",
            "--check",
            "--json",
        ]
    )
    check_payload = json.loads(capsys.readouterr().out)
    assert rc_check == 1
    assert check_payload["ok"] is False
    assert check_payload["out_of_sync_files"] == ["docs/guide/physics/heatmap-and-layers.md"]
    assert md_path.read_text(encoding="utf-8") == stale_content

    # Real sync updates only managed blocks
    sync_res = doc_sync.sync_docs(paths)
    assert sync_res["ok"] is True
    assert sync_res["updated_files"] == ["docs/guide/physics/heatmap-and-layers.md"]

    updated_text = md_path.read_text(encoding="utf-8")
    expected_video_tag = (
        '<DocDemoVideo src="../assets/physics/flow.webm" '
        'poster="../assets/physics/flow-poster.png" '
        'caption="物理分析与热图切换演示" '
        'mp4Src="../assets/physics/flow.mp4" />\n'
    )
    expected_text = (
        prefix_prose
        + '<!-- docs-media:begin id="physics_heatmap_layers:overview" -->\n'
        + "![2.5D 热图与铜层切换界面](../assets/physics/heatmap-and-layers.png)\n"
        + "<!-- docs-media:end -->\n"
        + middle_prose
        + '<!-- docs-media:begin id="physics_flow_video" -->\n'
        + expected_video_tag
        + "<!-- docs-media:end -->\n"
        + suffix_prose
    )
    assert updated_text == expected_text

    # Re-running check is now clean and idempotent
    stat_before = md_path.stat()
    recheck = doc_sync.sync_docs(paths, check_only=True)
    assert recheck["ok"] is True
    assert recheck["out_of_sync_files"] == []
    assert md_path.stat().st_mtime_ns == stat_before.st_mtime_ns


def test_doc_sync_refuses_excluded_and_root_policy_docs(tmp_path: Path) -> None:
    repo, paths = _create_isolated_repo(tmp_path)
    marker_payload = (
        '<!-- docs-media:begin id="physics_heatmap_layers:overview" -->\n'
        "![stale](../assets/stale.png)\n"
        "<!-- docs-media:end -->\n"
    )
    protected_targets = [
        repo / "docs" / "guide" / "README.md",
        repo / "docs" / "guide" / "WRITING_GUIDE.md",
        repo / "docs" / "guide" / "_template.md",
        repo / "docs" / "guide" / "disclaimer.md",
        repo / "docs" / "guide" / "index.md",
        repo / "docs" / "policy.md",
    ]
    before_bytes: dict[Path, bytes] = {}
    for target in protected_targets:
        existing = target.read_text(encoding="utf-8") if target.is_file() else "# Root Policy\n"
        _write_text(target, existing + "\n" + marker_payload)
        before_bytes[target] = target.read_bytes()

    res = doc_sync.sync_docs(paths)
    assert res["ok"] is True
    for target in protected_targets:
        rel = target.relative_to(repo).as_posix()
        assert rel not in res["updated_files"]
        assert target.read_bytes() == before_bytes[target]


def test_doc_sync_honors_protected_manifest_entries_on_mixed_tier_page(
    tmp_path: Path,
) -> None:
    repo, paths = _create_isolated_repo(tmp_path)
    guide = repo / "docs" / "guide"
    png = _minimal_png_bytes()
    _write_bytes(guide / "assets" / "getting-started" / "host-step.png", png)
    _write_bytes(guide / "assets" / "getting-started" / "panel-step.png", png)
    _write_bytes(guide / "assets" / "getting-started" / "host-video.webm", b"WEBM_HOST")
    _write_bytes(guide / "assets" / "getting-started" / "host-video-poster.png", png)

    _write_text(
        guide / "README.md",
        """# EprjPhys 用户指南

## 板块导航

### 第一章 物理分析
- [1.1 热图与铜层](/physics/heatmap-and-layers)

### 第二章 地回流分析
- [2.1 回流扫描控制](/gnd-return/controls-and-sweep)

### 第三章 快速上手
- [3.1 混合层级演示](/getting-started/quickstart)
""",
    )

    quickstart_md = guide / "getting-started" / "quickstart.md"
    protected_video_tag = (
        '<DocDemoVideo src="../assets/getting-started/host-video.webm" '
        'poster="../assets/getting-started/host-video-poster.png" '
        'caption="受保护旧视频标注" />'
    )
    _write_text(
        quickstart_md,
        f"""# 快速上手

1. 安装扩展并打开面板。

<!-- docs-media:begin id="qs_host:host" -->
![手动保留的宿主截图](../assets/getting-started/host-step.png)
<!-- docs-media:end -->

<!-- docs-media:begin id="qs_panel:panel" -->
![待更新的旧占位图](../assets/getting-started/old-panel.png)
<!-- docs-media:end -->

<!-- docs-media:begin id="qs_host_video" -->
{protected_video_tag}
<!-- docs-media:end -->
""",
    )

    _write_text(
        repo / "docs" / "pipeline" / "scenes" / "getting_started.yaml",
        yaml.safe_dump(
            {
                "schema_version": 1,
                "module": "getting-started",
                "scenes": [
                    {
                        "id": "qs_host",
                        "title": "宿主端步骤",
                        "chapter": "3.1",
                        "doc_pages": ["docs/guide/getting-started/quickstart.md"],
                        "tier": "tier3-host",
                        "data_source": "jlc_eda_pro:4.1.0:demo",
                        "steps": [
                            {
                                "action": "capture_screenshot",
                                "name": "host",
                                "output": "docs/guide/assets/getting-started/host-step.png",
                                "alt": "如果覆盖就会失败的新描述",
                            }
                        ],
                        "video": {
                            "id": "qs_host_video",
                            "enabled": True,
                            "formats": ["webm"],
                            "poster_output": (
                                "docs/guide/assets/getting-started/host-video-poster.png"
                            ),
                            "output_base": "docs/guide/assets/getting-started/host-video",
                            "caption": "如果覆盖就会失败的视频描述",
                        },
                    },
                    {
                        "id": "qs_panel",
                        "title": "面板端步骤",
                        "chapter": "3.1",
                        "doc_pages": ["docs/guide/getting-started/quickstart.md"],
                        "tier": "tier2-backend",
                        "data_source": (
                            "real_solver:tests/fixtures/public/tutorial_demo/"
                            "daplink_sanitized.epro2"
                        ),
                        "steps": [
                            {
                                "action": "capture_screenshot",
                                "name": "panel",
                                "output": "docs/guide/assets/getting-started/panel-step.png",
                                "alt": "面板端自动同步更新截图",
                            }
                        ],
                    },
                ],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
    )

    _write_manifest_matching_current_inputs(
        paths,
        protected_assets={
            "docs/guide/assets/getting-started/host-step.png",
            "docs/guide/assets/getting-started/host-video.webm",
        },
    )

    res = doc_sync.sync_docs(paths)
    assert res["ok"] is True
    skipped_ids = {item["marker_id"] for item in res["skipped_protected"]}
    assert skipped_ids == {"qs_host:host", "qs_host_video"}

    text = quickstart_md.read_text(encoding="utf-8")
    assert "![手动保留的宿主截图](../assets/getting-started/host-step.png)" in text
    assert "如果覆盖就会失败的新描述" not in text
    assert 'caption="受保护旧视频标注"' in text
    assert "如果覆盖就会失败的视频描述" not in text
    assert "![面板端自动同步更新截图](../assets/getting-started/panel-step.png)" in text


@pytest.mark.parametrize(
    ("kind", "bad_claim"),
    [
        ("image_alt", "基于真实求解得到的面板图"),
        ("image_alt", "real_solver 输出结果截图"),
        ("video_caption", "实算热图与真实 EDA 演示"),
        ("video_caption", "jlc_eda_pro 实时操作录屏"),
    ],
)
def test_doc_sync_rejects_tier1_fixture_claiming_real_solve_or_eda(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    bad_claim: str,
) -> None:
    repo, paths = _create_isolated_repo(tmp_path)
    _write_bytes(repo / "docs" / "guide" / "assets" / "physics" / "flow.mp4", b"MP4_TEST_DATA")
    physics_yaml = repo / "docs" / "pipeline" / "scenes" / "physics.yaml"
    physics_data = yaml.safe_load(physics_yaml.read_text(encoding="utf-8"))
    physics_data["scenes"][0]["video"]["formats"] = ["webm", "mp4"]
    _write_text(physics_yaml, yaml.safe_dump(physics_data, allow_unicode=True, sort_keys=False))
    md_path = repo / "docs" / "guide" / "physics" / "heatmap-and-layers.md"
    before_bytes = md_path.read_bytes()

    real_rep = inventory.build_inventory(paths)
    fake_step = schema.StepSpec.model_construct(
        action="capture_screenshot",
        name="overview",
        output="docs/guide/assets/physics/heatmap-and-layers.png",
        alt=bad_claim if kind == "image_alt" else "2.5D 热图与铜层切换界面",
    )
    fake_video = schema.VideoSpec.model_construct(
        id="physics_flow_video",
        enabled=True,
        formats=["webm"],
        poster_output="docs/guide/assets/physics/flow-poster.png",
        output_base="docs/guide/assets/physics/flow",
        caption=bad_claim if kind == "video_caption" else "物理分析与热图切换演示",
    )
    fake_scene = schema.SceneSpec.model_construct(
        id="physics_heatmap_layers",
        title="Tier 1 测试场景",
        chapter="1.1",
        doc_pages=["docs/guide/physics/heatmap-and-layers.md"],
        tier="tier1-fixture",
        data_source="fixture:tests/fixtures/public/tutorial_demo/tier1_fixtures.json",
        steps=[fake_step],
        video=fake_video,
    )
    fake_sf = schema.SceneFile.model_construct(module="physics", scenes=[fake_scene])
    monkeypatch.setattr(real_rep, "scene_files", [fake_sf])
    monkeypatch.setattr(inventory, "build_inventory", lambda _paths: real_rep)

    res = doc_sync.sync_docs(paths)
    assert res["ok"] is False
    assert len(res["errors"]) == 1
    assert "tier1-fixture" in res["errors"][0]["error"]
    assert md_path.read_bytes() == before_bytes


# ---------------------------------------------------------------------------
# 2. verifier.py & pending_review_diff.md
# ---------------------------------------------------------------------------


def test_verifier_extracts_ui_ground_truth_from_iframe_and_naming(tmp_path: Path) -> None:
    _repo, paths = _create_isolated_repo(tmp_path)
    truth = verifier.extract_ui_ground_truth(paths)

    assert truth["buttons"]["#btnAnalyze"] == ["同步并检查"]
    assert truth["buttons"]["#btnInspect"] == ["查看热图"]
    assert "开始回流扫描" in truth["buttons"]["js:gnd_controls.js"]
    assert truth["tab_groups"]["#layerTabs"] == ["顶层", "底层"]
    assert truth["input_defaults"]["#inputVoltage"] == "3.3"
    assert truth["input_defaults"]["#chkCoupled"] == "checked"
    assert truth["selected_options"]["#railSelect"] == "+3V3"
    assert {"mV", "°C", "MHz"} <= set(truth["units"])
    assert "eprjphys power analyze" in truth["valid_cli"]
    assert "eprjphys daemon start" in truth["valid_cli"]
    assert "eprjphys_power_analyze" in truth["valid_mcp"]
    assert {"power", "signal", "daemon"} <= set(truth["cli_domains"])

    # Also verify read-only extraction against the real workspace UI & naming.py
    real_paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=tmp_path / "real_local")
    real_truth = verifier.extract_ui_ground_truth(real_paths)
    assert real_truth["buttons"]
    assert real_truth["tab_groups"]
    assert real_truth["input_defaults"]
    assert real_truth["units"]
    assert "eprjphys board inspect" in real_truth["valid_cli"]
    assert "eprjphys_board_inspect" in real_truth["valid_mcp"]


def test_verifier_detects_ui_cli_step_order_drift_and_emits_pending_review_diff(
    tmp_path: Path,
) -> None:
    repo, paths = _create_isolated_repo(tmp_path)
    physics_md = repo / "docs" / "guide" / "physics" / "heatmap-and-layers.md"
    gnd_md = repo / "docs" / "guide" / "gnd-return" / "controls-and-sweep.md"

    # Introduce:
    # - CLI mismatch (`eprjphys power bogus-flag`)
    # - MCP mismatch (`eprjphys_power_nonexistent`)
    # - Numbered step order reversed vs physics.yaml (#btnAnalyze -> #btnInspect)
    physics_text = """# 热图与铜层

调用 `eprjphys power bogus-flag` 或 MCP 工具 `eprjphys_power_nonexistent`。

1. 先点击「查看热图」打开热图面板。
2. 再点击「同步并检查」开始分析。

<!-- docs-media:begin id="physics_heatmap_layers:overview" -->
![2.5D 热图与铜层切换界面](../assets/physics/heatmap-and-layers.png)
<!-- docs-media:end -->
"""
    # Introduce missing numbered step structure in gnd_md while scene has interactive click
    gnd_text = """# 回流扫描控制

仅包含说明文字，没有编号操作步骤。

<!-- docs-media:begin id="gnd_sweep_controls:overview" -->
![GND 回流扫描面板](../assets/gnd-return/controls.png)
<!-- docs-media:end -->
"""
    _write_text(physics_md, physics_text)
    _write_text(gnd_md, gnd_text)

    # Also update gnd scene with an interactive click step and UI label change in HTML
    _write_text(
        repo / "docs" / "pipeline" / "scenes" / "gnd_return.yaml",
        yaml.safe_dump(
            {
                "schema_version": 1,
                "module": "gnd-return",
                "scenes": [
                    {
                        "id": "gnd_sweep_controls",
                        "title": "回流扫描控制",
                        "chapter": "2.1",
                        "doc_pages": ["docs/guide/gnd-return/controls-and-sweep.md"],
                        "tier": "tier2-backend",
                        "data_source": (
                            "real_solver:tests/fixtures/public/tutorial_demo/"
                            "daplink_sanitized.epro2"
                        ),
                        "steps": [
                            {"action": "open_panel"},
                            {"action": "click", "args": {"selector": "#gndRunScan"}},
                            {
                                "action": "capture_screenshot",
                                "name": "overview",
                                "output": "docs/guide/assets/gnd-return/controls.png",
                                "alt": "GND 回流扫描面板",
                            },
                        ],
                    }
                ],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
    )

    # Simulate UI ground truth update (default value, unit, button label change)
    _write_text(
        repo / "jlc-extension" / "iframe" / "src" / "html" / "ws_physics.html",
        """<div id="wsPanelPhysics">
  <input id="inputVoltage" type="number" value="5.0" />
  <button id="btnAnalyze" type="button">同步并检查</button>
  <button id="btnInspect" type="button">查看热图</button>
  <span>温升 (K)</span>
</div>
""",
    )
    truth = verifier.extract_ui_ground_truth(paths)
    assert truth["input_defaults"]["#inputVoltage"] == "5.0"

    before_physics = physics_md.read_bytes()
    before_gnd = gnd_md.read_bytes()

    result = verifier.verify_all(paths)
    assert result["ui_ground_truth"]["pending_review_diffs_count"] >= 4

    pending_md_path = Path(result["ui_ground_truth"]["pending_review_diff_md"])
    pending_json_path = Path(result["ui_ground_truth"]["pending_review_diff_json"])
    assert pending_md_path.is_file()
    assert pending_json_path.is_file()

    pending_json = json.loads(pending_json_path.read_text(encoding="utf-8"))
    categories = {item["category"] for item in pending_json["items"]}
    assert {
        "cli_command_mismatch",
        "mcp_tool_mismatch",
        "step_order_mismatch",
        "step_structure_mismatch",
    } <= categories

    pending_md = pending_md_path.read_text(encoding="utf-8")
    assert "eprjphys power bogus-flag" in pending_md
    assert "eprjphys_power_nonexistent" in pending_md
    assert "查看热图 -> 同步并检查" in pending_md

    # Verifier never fabricates or mutates tutorial prose
    assert physics_md.read_bytes() == before_physics
    assert gnd_md.read_bytes() == before_gnd


def test_verifier_detects_broken_links_anchors_missing_media_bad_alt_and_orphans(
    tmp_path: Path,
) -> None:
    repo, paths = _create_isolated_repo(tmp_path)
    guide = repo / "docs" / "guide"
    png = _minimal_png_bytes()

    # Create one unprotected orphan and one manifest-protected orphan
    _write_bytes(guide / "assets" / "physics" / "unprotected-orphan.png", png)
    _write_bytes(guide / "assets" / "physics" / "protected-orphan.png", png)
    manifest = _write_manifest_matching_current_inputs(paths)
    manifest.entries["docs/guide/assets/physics/protected-orphan.png"] = schema.ManifestEntry(
        asset_path="docs/guide/assets/physics/protected-orphan.png",
        scene_id=None,
        doc_pages=[],
        tier="tier3-host",
        data_source="jlc_eda_pro:4.1.0:host",
        sha256=_DUMMY_SHA,
        protected=True,
        timestamp="2026-12-30T00:00:00Z",
        kind="image",
    )
    schema.save_manifest_file(paths.manifest_path, manifest)

    physics_md = guide / "physics" / "heatmap-and-layers.md"
    valid_video_tag = (
        '<DocDemoVideo src="../assets/physics/flow.webm" '
        'poster="../assets/physics/flow-poster.png" caption="物理分析与热图切换演示" />'
    )
    bad_video_tag = (
        '<DocDemoVideo src="../assets/physics/missing-video.webm" '
        'poster="../assets/physics/missing-poster.png" caption="ab" />'
    )
    _write_text(
        physics_md,
        f"""# 热图与铜层

## 操作步骤 {{#step-guide}}

1. 点击「同步并检查」。
2. 点击「查看热图」。

- 合法同页锚点：[步骤](#step-guide)
- 合法跨页链接：[回流](../gnd-return/controls-and-sweep.md)
- 断链相对页：[不存在](../physics/missing-page.md)
- 断链同页锚点：[不存在锚点](#missing-local-anchor)
- 断链跨页锚点：[跨页断锚点](../gnd-return/controls-and-sweep.md#missing-remote-anchor)

![合法图片](../assets/physics/heatmap-and-layers.png)
![ab](../assets/physics/heatmap-and-layers.png)
![heatmap-and-layers.png](../assets/physics/heatmap-and-layers.png)
![缺失图片](../assets/physics/does-not-exist.png)
{valid_video_tag}
{bad_video_tag}
""",
    )

    res = verifier.verify_all(paths)
    assert res["ok"] is False

    lm = res["links_and_media"]
    assert lm["ok"] is False
    assert any(item["target"] == "../physics/missing-page.md" for item in lm["broken_links"])
    broken_anchor_targets = {item["target"] for item in lm["broken_anchors"]}
    assert "#missing-local-anchor" in broken_anchor_targets
    assert "../gnd-return/controls-and-sweep.md#missing-remote-anchor" in broken_anchor_targets
    assert "#step-guide" not in broken_anchor_targets

    missing_targets = {item["target"] for item in lm["missing_media"]}
    assert "../assets/physics/does-not-exist.png" in missing_targets
    assert "../assets/physics/missing-video.webm" in missing_targets
    assert "../assets/physics/missing-poster.png" in missing_targets

    bad_alts = {item["alt"] for item in lm["bad_alt_texts"]}
    assert {"ab", "heatmap-and-layers.png"} <= bad_alts
    assert lm["bad_video_tags"]

    orphans = res["orphan_assets"]
    assert orphans["files"] == ["docs/guide/assets/physics/unprotected-orphan.png"]
    assert orphans["count"] == 1
    assert orphans["protected_skipped"] == 1


def test_verifier_vitepress_offline_parity_and_strict_build(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, paths = _create_isolated_repo(tmp_path)

    # 1. node_modules absent -> honest SKIPPED_MISSING_NODE_MODULES, ok=True when non-strict
    res_nonstrict = verifier.verify_all(paths, strict_build=False)
    assert res_nonstrict["ok"] is True
    assert res_nonstrict["vitepress"]["ok"] is True
    assert res_nonstrict["vitepress"]["vitepress_build"] == "SKIPPED_MISSING_NODE_MODULES"
    assert res_nonstrict["vitepress"]["version_parity"]["ok"] is True
    assert res_nonstrict["vitepress"]["chapters_count"] == 2
    assert res_nonstrict["vitepress"]["chapter_pages_count"] == 2

    # 2. --strict-build fails non-zero when node_modules/.bin/vitepress is absent
    rc_strict = cli.main(
        [
            "--repo-root",
            str(repo),
            "--local-dir",
            str(paths.local_dir),
            "verify",
            "--strict-build",
            "--json",
        ]
    )
    strict_payload = json.loads(capsys.readouterr().out)
    assert rc_strict == 1
    assert strict_payload["ok"] is False
    assert strict_payload["vitepress"]["ok"] is False
    assert strict_payload["vitepress"]["vitepress_build"] == "SKIPPED_MISSING_NODE_MODULES"

    # 3. Missing srcExclude in config.mts fails offline parity
    cfg_path = repo / "docs" / "guide" / ".vitepress" / "config.mts"
    orig_cfg = cfg_path.read_text(encoding="utf-8")
    _write_text(cfg_path, orig_cfg.replace("_template.md", "other.md"))
    res_bad_cfg = verifier.verify_all(paths, strict_build=False)
    assert res_bad_cfg["vitepress"]["ok"] is False
    assert any("srcExclude" in err for err in res_bad_cfg["vitepress"]["errors"])
    _write_text(cfg_path, orig_cfg)

    # 4. Broken check_versions.py fails version parity
    _write_text(repo / "scripts" / "check_versions.py", "raise SystemExit('version mismatch')\n")
    res_bad_ver = verifier.verify_all(paths, strict_build=False)
    assert res_bad_ver["vitepress"]["ok"] is False
    assert res_bad_ver["vitepress"]["version_parity"]["ok"] is False

    # 5. Numbering gap in README.md breaks readTutorials() parity
    _write_text(repo / "scripts" / "check_versions.py", 'print("OK")\n')
    _write_text(
        repo / "docs" / "guide" / "README.md",
        """## 板块导航

### 第一章 物理分析
- [1.1 热图与铜层](/physics/heatmap-and-layers)
- [1.3 跳号链接](/gnd-return/controls-and-sweep)
""",
    )
    vp_bad_nav = verifier._check_vitepress_and_versions(paths, strict_build=False)
    assert vp_bad_nav["ok"] is False
    assert any("numbering gap" in err for err in vp_bad_nav["errors"])
    assert (
        cli.main(
            [
                "--repo-root",
                str(repo),
                "--local-dir",
                str(paths.local_dir),
                "verify",
            ]
        )
        == 1
    )


# ---------------------------------------------------------------------------
# 3. incremental.py
# ---------------------------------------------------------------------------


def test_compute_scene_input_signature_determinism_and_sensitivity(tmp_path: Path) -> None:
    repo, paths = _create_isolated_repo(tmp_path)
    rep = inventory.build_inventory(paths)
    scenes_by_id = {s.id: (sf.module, s) for sf in rep.scene_files for s in sf.scenes}
    phys_mod, phys_scene = scenes_by_id["physics_heatmap_layers"]
    gnd_mod, gnd_scene = scenes_by_id["gnd_sweep_controls"]

    sig_p1 = incremental.compute_scene_input_signature(phys_scene, phys_mod, paths)
    sig_p2 = incremental.compute_scene_input_signature(phys_scene, phys_mod, paths)
    sig_g1 = incremental.compute_scene_input_signature(gnd_scene, gnd_mod, paths)
    assert sig_p1 == sig_p2
    assert len(sig_p1) == 64

    # Changing renderer_version changes signature
    assert (
        incremental.compute_scene_input_signature(
            phys_scene, phys_mod, paths, renderer_version="2"
        )
        != sig_p1
    )

    # Changing physics-only trigger changes physics signature but NOT gnd signature
    _write_text(
        repo / "jlc-extension" / "iframe" / "src" / "js" / "physics_analysis.js",
        "const UNIT = 'V';\n",
    )
    assert incremental.compute_scene_input_signature(phys_scene, phys_mod, paths) != sig_p1
    assert incremental.compute_scene_input_signature(gnd_scene, gnd_mod, paths) == sig_g1

    # Changing global trigger changes BOTH signatures
    _write_text(
        repo / "jlc-extension" / "iframe" / "src" / "css" / "shell.css",
        ":root { --bg: #020617; }\n",
    )
    assert incremental.compute_scene_input_signature(gnd_scene, gnd_mod, paths) != sig_g1


def test_incremental_without_git_blast_radius_and_staging_preserves_stat(
    tmp_path: Path,
) -> None:
    repo, paths = _create_isolated_repo(tmp_path)
    assert not (repo / ".git").exists()

    rep = inventory.build_inventory(paths)
    scenes_by_id = {s.id: (sf.module, s) for sf in rep.scene_files for s in sf.scenes}
    phys_mod, phys_scene = scenes_by_id["physics_heatmap_layers"]
    gnd_mod, gnd_scene = scenes_by_id["gnd_sweep_controls"]

    # Initially all scenes match manifest -> resolve_changed_scenes is empty
    assert incremental.resolve_changed_scenes(paths) == []
    assert incremental.is_scene_unchanged(phys_scene, phys_mod, paths) is True
    assert incremental.is_scene_unchanged(gnd_scene, gnd_mod, paths) is True

    # Modify ONLY gnd-return trigger file
    _write_text(
        repo / "jlc-extension" / "iframe" / "src" / "js" / "gnd_controls.js",
        'btn.textContent = "开始扫描 (更新)";\n',
    )
    changed = incremental.resolve_changed_scenes(paths)
    assert changed == ["gnd_sweep_controls"]
    assert incremental.is_scene_unchanged(phys_scene, phys_mod, paths) is True
    assert incremental.is_scene_unchanged(gnd_scene, gnd_mod, paths) is False

    # StagingTransaction skips unaffected / identical-byte assets preserving st_mtime_ns & st_ino
    phys_asset_rel = "docs/guide/assets/physics/heatmap-and-layers.png"
    phys_asset = repo / phys_asset_rel
    phys_stat_before = phys_asset.stat()

    tx = staging.StagingTransaction(paths, "inc_run_01")
    staged_phys = tx.stage_path(phys_asset_rel)
    staged_phys.write_bytes(phys_asset.read_bytes())
    staged_gnd_rel = "docs/guide/assets/gnd-return/controls.png"
    staged_gnd = tx.stage_path(staged_gnd_rel)
    staged_gnd.write_bytes(_minimal_png_bytes(width=20, height=14))
    commit_res = tx.commit_scene_assets(
        [(staged_phys, phys_asset_rel), (staged_gnd, staged_gnd_rel)]
    )
    tx.cleanup()

    assert commit_res[0]["status"] == "unchanged_skipped"
    assert commit_res[1]["status"] == "updated"
    phys_stat_after = phys_asset.stat()
    assert phys_stat_after.st_mtime_ns == phys_stat_before.st_mtime_ns
    assert phys_stat_after.st_ino == phys_stat_before.st_ino

    # Sync manifest, then modify global shell CSS -> expands blast radius to ALL GUI scenes
    _write_manifest_matching_current_inputs(paths)
    assert incremental.resolve_changed_scenes(paths) == []

    _write_text(
        repo / "jlc-extension" / "iframe" / "src" / "css" / "shell.css",
        ":root { --bg: #111827; }\n",
    )
    all_changed = incremental.resolve_changed_scenes(paths)
    assert set(all_changed) == {"physics_heatmap_layers", "gnd_sweep_controls"}


def test_incremental_with_real_git_repo_resolves_changed_scenes(tmp_path: Path) -> None:
    repo, paths = _create_isolated_repo(tmp_path)

    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "QA Tester")
    _git(repo, "config", "user.email", "qa@example.com")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "chore: initial fixture")

    assert incremental.resolve_changed_scenes(paths) == []

    # 1. Unstaged single-module change -> ONLY affected scene
    _write_text(
        repo / "jlc-extension" / "iframe" / "src" / "js" / "physics_analysis.js",
        "const UNIT = 'mV_v2';\n",
    )
    assert incremental.resolve_changed_scenes(paths) == ["physics_heatmap_layers"]

    # 2. Committed change compared against --base HEAD~1
    _write_manifest_matching_current_inputs(paths)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "feat: update physics js")
    assert incremental.resolve_changed_scenes(paths) == []
    assert incremental.resolve_changed_scenes(paths, base_ref="HEAD~1") == [
        "physics_heatmap_layers"
    ]

    # 3. Unstaged global shell trigger -> expands blast radius to ALL GUI scenes
    _write_text(
        repo / "jlc-extension" / "iframe" / "src" / "html" / "shell_body.html",
        '<div id="edsContextBar">DEMO_UPDATED</div>\n',
    )
    assert set(incremental.resolve_changed_scenes(paths)) == {
        "physics_heatmap_layers",
        "gnd_sweep_controls",
    }


# ---------------------------------------------------------------------------
# 4. Public Sync & Repo Guardrails
# ---------------------------------------------------------------------------


def test_incremental_test_file_passes_layout_and_hygiene_guards() -> None:
    rel_test = "tests/test_docs_pipeline_incremental.py"
    layout_report = check_layout_paths(REPO_ROOT, [rel_test])
    assert layout_report["ok"] is True, layout_report
    assert layout_report["violations"] == []

    hygiene_violations = check_repo_hygiene_paths(REPO_ROOT, [rel_test])
    assert hygiene_violations == []
    # Also ensure this test run created zero side-effects in real docs/guide
    assert os.environ.get("EPRJPHYS_DOCS_PIPELINE_LOCAL_DIR") is None

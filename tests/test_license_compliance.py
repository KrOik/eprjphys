"""Automated license, third-party notice, and release archive compliance checks."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"
REQUIRED_LICENSE_FILES: tuple[str, ...] = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
)


def _load_build_eext():
    path = EXT_DIR / "build_eext.py"
    spec = importlib.util.spec_from_file_location("_test_license_build_eext", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _canonical_apache_terms() -> str:
    root_license = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    end_marker = "   END OF TERMS AND CONDITIONS"
    assert end_marker in root_license
    return root_license.split(end_marker, 1)[0].strip() + "\n\n" + end_marker


def _verify_wheel_licenses(wheel_path: Path, version: str) -> None:
    dist = f"eprjphys-{version}.dist-info"
    with zipfile.ZipFile(wheel_path, "r") as zf:
        names = set(zf.namelist())
        for rel in REQUIRED_LICENSE_FILES:
            arcname = f"{dist}/licenses/{rel}"
            assert arcname in names, f"Wheel missing required license file: {arcname}"
            assert zf.read(arcname) == (REPO_ROOT / rel).read_bytes(), (
                f"Wheel license file {arcname} does not match repository {rel}"
            )


def _verify_eext_licenses(eext_path: Path) -> None:
    with zipfile.ZipFile(eext_path, "r") as zf:
        names = set(zf.namelist())
        for rel in REQUIRED_LICENSE_FILES:
            assert rel in names, f".eext archive missing required license file: {rel}"
            assert zf.read(rel) == (REPO_ROOT / rel).read_bytes(), (
                f".eext license file {rel} does not match repository {rel}"
            )


def test_opentelemetry_apache_license_matches_root_license_verbatim() -> None:
    notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    section_match = re.search(
        r"## 10\. OpenTelemetry Python & OTLP Specification.*?```text\n(.*?)\n```",
        notices,
        flags=re.S,
    )
    assert section_match is not None, "Section 10 OpenTelemetry block not found"
    block = section_match.group(1)
    end_marker = "   END OF TERMS AND CONDITIONS"
    assert end_marker in block
    extracted_terms = block.split(end_marker, 1)[0].strip() + "\n\n" + end_marker
    expected_terms = _canonical_apache_terms()
    assert extracted_terms == expected_terms


def test_third_party_notices_covers_three_noto_serif_sc_and_apache_demo() -> None:
    notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")

    # three (MIT)
    assert "https://github.com/mrdoob/three.js" in notices
    assert "scene/package.json" in notices
    assert "three.js authors" in notices

    # Noto Serif SC (SIL OFL-1.1)
    ofl_text = (REPO_ROOT / "scene" / "media" / "OFL.txt").read_text(encoding="utf-8").strip()
    assert "Noto Serif SC" in notices
    assert "scene/media/headlines.woff2" in notices
    assert ofl_text in notices

    # Canvas MIT attributions
    assert "@tscircuit/circuit-to-canvas" in notices
    assert "InteractiveHtmlBom" in notices

    # Original Apache-2.0 reference board provenance (no GPL-3.0 board or license file)
    assert not (REPO_ROOT / "LICENSES" / "GPL-3.0-only.txt").exists()
    assert "GPL-3.0" not in notices
    assert "LICENSES/GPL-3.0-only.txt" not in notices
    assert "src/eprjphys/demo/eprjphys_demo.epro2" in notices
    assert "scripts/build_demo_board.py" in notices


def test_web_and_offline_license_emitters_include_bundled_canvas_notices() -> None:
    for rel in ("docs/guide/.vitepress/landing.mts", "scene/offline.js"):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "OFL.txt" in src, f"{rel} missing Noto Serif SC OFL.txt"
        assert "LICENSE" in src, f"{rel} missing three/LICENSE"
        assert "@tscircuit/circuit-to-canvas" in src, f"{rel} missing @tscircuit/circuit-to-canvas"
        assert "InteractiveHtmlBom" in src, f"{rel} missing InteractiveHtmlBom"


def test_readme_and_docs_guide_license_disclose_dual_license_scope() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Apache-2.0" in readme
    assert "CC BY-NC-SA 4.0" in readme
    assert "docs/guide/LICENSE" in readme
    assert "docs/guide/disclaimer.md" in readme

    guide_license = REPO_ROOT / "docs" / "guide" / "LICENSE"
    assert guide_license.is_file()
    guide_text = guide_license.read_text(encoding="utf-8")
    assert "CC BY-NC-SA 4.0" in guide_text
    assert "Apache-2.0" in guide_text or "Apache License, Version 2.0" in guide_text
    assert "docs/guide/disclaimer.md" in guide_text


def test_built_wheel_sdist_and_eext_bundle_all_required_license_files(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    assert uv is not None, "uv must be available to build distribution artifacts"

    be = _load_build_eext()
    version = be.project_engine_version(REPO_ROOT)

    dist_dir = tmp_path / "dist"
    proc = subprocess.run(
        [uv, "build", "--out-dir", str(dist_dir)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert proc.returncode == 0, f"uv build failed:\n{proc.stdout}\n{proc.stderr}"

    wheel_path = dist_dir / f"eprjphys-{version}-py3-none-any.whl"
    sdist_path = dist_dir / f"eprjphys-{version}.tar.gz"
    assert wheel_path.is_file()
    assert sdist_path.is_file()

    # 1. Verify wheel contains all required license files, zero GPL-3.0 files, and passes validate_engine_wheel
    _verify_wheel_licenses(wheel_path, version)
    with zipfile.ZipFile(wheel_path, "r") as zf:
        assert not any("GPL" in name.upper() for name in zf.namelist()), (
            "Wheel must not contain any GPL license files"
        )
    be.validate_engine_wheel(wheel_path.read_bytes(), version)

    # 2. Verify sdist contains all required license files and zero GPL-3.0 files
    with tarfile.open(sdist_path, "r:gz") as tf:
        sdist_names = set(tf.getnames())
        prefix = f"eprjphys-{version}"
        for rel in REQUIRED_LICENSE_FILES:
            assert f"{prefix}/{rel}" in sdist_names, f"sdist missing {rel}"
        assert not any("GPL" in name.upper() for name in sdist_names), (
            "sdist must not contain any GPL license files"
        )

    # 3. Build .eext archive and verify archive licenses, zero GPL-3.0 content, and size budget
    out_eext = tmp_path / "eprjphys.eext"
    be.build_eext(
        EXT_DIR,
        out_eext,
        build_stamp=f"{version}+license+202612290000",
        minify=True,
        embed_wheel=None,
        embed_skills_mcp=True,
        include_ota_sources=False,
    )
    assert out_eext.is_file()
    assert out_eext.stat().st_size <= be.MAX_EEXT_SIZE_BYTES
    _verify_eext_licenses(out_eext)
    with zipfile.ZipFile(out_eext, "r") as zf:
        assert not any("GPL" in name.upper() for name in zf.namelist()), (
            ".eext archive must not contain any GPL license files"
        )
        iframe_html = zf.read("iframe/index.html").decode("utf-8", errors="ignore")
        assert "offline-demo-stm32f103" not in iframe_html
        assert "立创地阔星" not in iframe_html

    # 4. Removing any required license file from the wheel must fail validation
    dist_info = f"eprjphys-{version}.dist-info"
    for removed in REQUIRED_LICENSE_FILES:
        stripped_whl = tmp_path / f"missing_{Path(removed).name}.whl"
        target_arc = f"{dist_info}/licenses/{removed}"
        with (
            zipfile.ZipFile(wheel_path, "r") as zin,
            zipfile.ZipFile(stripped_whl, "w") as zout,
        ):
            for info in zin.infolist():
                if info.filename != target_arc:
                    zout.writestr(info, zin.read(info.filename))
        with pytest.raises(ValueError, match="missing required license files"):
            be.validate_engine_wheel(stripped_whl.read_bytes(), version)
        with pytest.raises(AssertionError, match="Wheel missing required license file"):
            _verify_wheel_licenses(stripped_whl, version)

    # 5. Removing any required license file from .eext must fail archive verification
    for removed in REQUIRED_LICENSE_FILES:
        stripped_eext = tmp_path / f"missing_{Path(removed).name}.eext"
        with (
            zipfile.ZipFile(out_eext, "r") as zin,
            zipfile.ZipFile(stripped_eext, "w") as zout,
        ):
            for info in zin.infolist():
                if info.filename != removed:
                    zout.writestr(info, zin.read(info.filename))
        with pytest.raises(AssertionError, match=r"\.eext archive missing required license file"):
            _verify_eext_licenses(stripped_eext)

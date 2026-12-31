"""Tests for JS/CSS/HTML/Python minification, backend wheel bundling, and inline download."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_minify_preserves_physics_page_descendant_selectors() -> None:
    mb = _load_module("_test_minify_bundle", EXT_DIR / "minify_bundle.py")
    css = (EXT_DIR / "iframe/src/css/physics_thermal.css").read_text(encoding="utf-8")
    packed = mb.minify_css(css)
    assert ".thermal-open :is(" in packed
    assert ".thermal-open .ws-phy-params :is(" in packed
    assert mb.minify_css(".tab:is(.active) { color: red; }") == ".tab:is(.active){color:red}"


@pytest.mark.node
def test_minify_js_preserves_strings_templates_and_regexes_while_stripping_comments() -> None:
    mb = _load_module("_test_minify_bundle", EXT_DIR / "minify_bundle.py")
    sample = r"""
    // Leading comment
    const url = 'http://127.0.0.1:49620//keep'; /* inline block comment */
    const re = /^https?:\/\/(?:127\.0\.0\.1|localhost)/i; // trailing comment
    const tpl = `line 1
      ${1 + /* nested comment */ 2} // inside template expr? no, outside
    line 3`;
    /*
     * Multi-line comment between ASI statements
     */
    const a = 1
    /* block with
       newline */
    const b = 2
    """
    out = mb.minify_js(sample)
    assert "Leading comment" not in out
    assert "inline block comment" not in out
    assert "trailing comment" not in out
    assert "nested comment" not in out
    assert "http://127.0.0.1:49620//keep" in out
    assert r"/^https?:\/\/(?:127\.0\.0\.1|localhost)/i" in out
    assert "line 1" in out and "line 3" in out

    node = shutil.which("node")
    if node:
        check_js = (
            out
            + "\nconst assert = require('node:assert/strict');"
            + "assert.equal(a + b, 3);"
            + "assert.ok(re.test(url));"
            + r"assert.equal(tpl, 'line 1\n      3 // inside template expr? "
            r"no, outside\n    line 3');"
        )
        subprocess.run([node, "-e", check_js], check=True, timeout=10)


def test_slim_python_source_strips_comments_and_preserves_ast() -> None:
    mb = _load_module("_test_minify_bundle", EXT_DIR / "minify_bundle.py")
    py_src = '''"""Module docstring preserved."""

# Top-level comment to strip
def calc(x: int) -> int:
    # Inner comment
    msg = "# not a comment"
    return x + len(msg)  # trailing comment
'''
    slim = mb.slim_python_source(py_src)
    assert "Top-level comment" not in slim
    assert "Inner comment" not in slim
    assert "trailing comment" not in slim
    assert '"""Module docstring preserved."""' in slim
    assert '"# not a comment"' in slim


@pytest.mark.node
def test_packaged_eext_minified_scripts_parse_cleanly_and_embed_wheel_under_5mb(
    tmp_path: Path,
    engine_wheel: Path,
) -> None:
    be = _load_module("_test_build_eext", EXT_DIR / "build_eext.py")

    version = be.project_engine_version(REPO_ROOT)
    fake_whl = engine_wheel
    expected_sha = hashlib.sha256(fake_whl.read_bytes()).hexdigest()

    out_eext = tmp_path / "bundled.eext"
    be.build_eext(
        EXT_DIR,
        out_eext,
        build_stamp=f"{version}+test+202612241455",
        minify=True,
        embed_wheel=fake_whl,
        embed_skills_mcp=True,
    )
    assert out_eext.is_file()
    assert out_eext.stat().st_size <= be.MAX_EEXT_SIZE_BYTES

    with zipfile.ZipFile(out_eext, "r") as zf:
        names = set(zf.namelist())
        assert "bundle/manifest.json" in names
        manifest = json.loads(zf.read("bundle/manifest.json").decode("utf-8"))
        extension = json.loads(zf.read("extension.json"))
        assert manifest["extension_version"] == manifest["version"] == extension["version"]
        assert manifest["engine_version"] == version
        assert b"__EPRJPHYS_ENGINE_VERSION__" not in zf.read("iframe/index.html")
        assert manifest["filename"] == fake_whl.name
        assert manifest["sha256"] == expected_sha
        assert manifest["universal"] is True
        assert manifest["solid"] is True

        # Solid LZMA1 archive stores deduplicated wheel + skills without raw duplicate archives
        solid_pack = manifest["solid_pack"]
        assert solid_pack["format"] == "eprjphys-solid-lzma1-v1"
        pack_arc = f"bundle/{solid_pack['filename']}"
        assert pack_arc in names
        assert f"bundle/{fake_whl.name}" not in names
        pack_raw = zf.read(pack_arc)
        assert len(pack_raw) == solid_pack["size_bytes"]
        assert hashlib.sha256(pack_raw).hexdigest() == solid_pack["sha256"]

        reconstructed_whl = be.reconstruct_bundled_wheel_bytes(zf)
        be.validate_engine_wheel(reconstructed_whl, version)
        with (
            zipfile.ZipFile(fake_whl, "r") as z_orig,
            zipfile.ZipFile(tmp_path / "recon.whl", "w") as _,
        ):
            (tmp_path / "recon.whl").write_bytes(reconstructed_whl)
            with zipfile.ZipFile(tmp_path / "recon.whl", "r") as z_rec:
                assert z_rec.namelist() == z_orig.namelist()
                for member in z_orig.namelist():
                    assert z_rec.read(member) == z_orig.read(member), member

        reconstructed_stored = be.reconstruct_bundled_wheel_bytes(
            zf, compression=zipfile.ZIP_STORED, compresslevel=None
        )
        assert hashlib.sha256(reconstructed_stored).hexdigest() == solid_pack["stored_wheel_sha256"]

        # Verify Skills & MCP bundle is also deduplicated into solid pack and hash-verified
        skills_info = manifest["skills_mcp"]
        assert skills_info["solid"] is True
        assert f"bundle/{skills_info['filename']}" not in names
        skills_raw = be.reconstruct_bundled_skills_zip_bytes(zf)
        (tmp_path / "skills_check.zip").write_bytes(skills_raw)
        with zipfile.ZipFile(tmp_path / "skills_check.zip", "r") as szf:
            snames = set(szf.namelist())
            for name in snames:
                assert not re.search(rb"kicad|pcbnew|\bkkt\b", szf.read(name), re.I), name
            assert "AGENT-SETUP.md" in snames
            assert "skills/eprjphys/SKILL.md" in snames
            assert "skills/eprjphys/tool-contract.md" in snames
            expected = {
                path.relative_to(REPO_ROOT).as_posix(): path.read_bytes()
                for path in (REPO_ROOT / "skills/eprjphys").rglob("*.md")
            }
            assert sorted(n for n in szf.namelist() if n.startswith("skills/")) == sorted(expected)
            for name, content in expected.items():
                assert szf.read(name) == content, name
            assert "mcp/server.json" in snames
            packages = json.loads(szf.read("mcp/server.json"))["packages"]
            http = json.loads(szf.read("mcp/mcp-config.http.json"))["mcpServers"]["eprjphys"]
            assert http == {"type": "streamable-http", "url": "http://127.0.0.1:49620/mcp"}
            assert http in [pkg["transport"] for pkg in packages]
            assert "mcp/mcp-config.stdio.json" in snames
            assert "mcp/codex-mcp.stdio.toml" in snames

        # Packaged iframe/index.html must be strictly smaller than un-minified source
        packaged_html = zf.read("iframe/index.html").decode("utf-8")
        raw_html = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        assert len(packaged_html) < len(raw_html)

        # Verify every <script> block and standalone JS file parses cleanly in Node VM
        node = shutil.which("node")
        if node:
            scripts = re.findall(r"<script\b[^>]*>(.*?)</script>", packaged_html, flags=re.S | re.I)
            assert len(scripts) >= 1
            assert "hot_update.js" not in names
            payload = {
                "dist": zf.read("dist/index.js").decode("utf-8"),
                "task": zf.read("task_module.js").decode("utf-8"),
                "inlineScripts": scripts,
            }
            payload_file = tmp_path / "scripts.json"
            payload_file.write_text(json.dumps(payload), encoding="utf-8")
            verify_node = (
                "const fs = require('node:fs'), vm = require('node:vm');"
                "const p = JSON.parse(fs.readFileSync(process.argv[1], 'utf8'));"
                "new vm.Script(p.dist, {filename:'dist/index.js'});"
                "new vm.Script(p.task, {filename:'task_module.js'});"
                "p.inlineScripts.forEach((s, i) => new vm.Script(s, {filename:'iframe#'+i}));"
            )
            subprocess.run([node, "-e", verify_node, str(payload_file)], check=True, timeout=15)

    # Budget gate must fail-closed if max_size_bytes is exceeded
    previous = out_eext.read_bytes()
    with pytest.raises(ValueError, match="exceeds size budget"):
        be.build_eext(
            EXT_DIR,
            out_eext,
            build_stamp="0.4.0+test+202612241430",
            embed_wheel=fake_whl,
            max_size_bytes=1024,
        )
    assert out_eext.read_bytes() == previous


@pytest.mark.parametrize("tag", ["0.0.1-py3-none-any", "0.4.2-cp312-cp312-win_amd64"])
def test_reject_mismatched_wheel_before_overwriting_output(tmp_path, tag):
    be = _load_module("_test_build_eext", EXT_DIR / "build_eext.py")
    wrong = tmp_path / f"eprjphys-{tag}.whl"
    wrong.write_bytes(b"wrong")
    output = tmp_path / "test.eext"
    output.write_bytes(b"previous")
    with pytest.raises(ValueError, match="universal engine"):
        be.build_eext(EXT_DIR, output, embed_wheel=wrong, minify=False)
    assert output.read_bytes() == b"previous"


def test_esbuild_fails_closed_and_preserves_non_script_text():
    mb = _load_module("_test_minify_bundle", EXT_DIR / "minify_bundle.py")
    with pytest.raises(ValueError, match="esbuild failed"):
        mb.minify_js("function broken( {")
    page = '<pre>  keep  </pre><script type="application/json">{"x": "  "}</script>'
    assert mb.minify_html(page) == page


@pytest.mark.parametrize(
    "original,wrong",
    [
        (b"Requires-Python: >=3.11", b"Requires-Python: ==3.12"),
        (b"Tag: py3-none-any", b"Tag: cp312-cp312-win_amd64"),
        (b"Name: eprjphys", b"Name: stale"),
        (b"Root-Is-Purelib: true", b"Root-Is-Purelib: false"),
    ],
)
def test_reject_renamed_incompatible_wheel(engine_wheel, original, wrong):
    be = _load_module("_test_build_eext", EXT_DIR / "build_eext.py")
    version = be.project_engine_version(REPO_ROOT)
    with zipfile.ZipFile(engine_wheel) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    with zipfile.ZipFile(engine_wheel, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data.replace(original, wrong))
    with pytest.raises(ValueError, match="wheel metadata"):
        be.validate_engine_wheel(engine_wheel.read_bytes(), version)


def test_preflight_rechecks_the_transformed_page(tmp_path, monkeypatch):
    be = _load_module("_test_build_eext", EXT_DIR / "build_eext.py")
    driver = be._load_minify_module(EXT_DIR)
    monkeypatch.setattr(be, "_load_minify_module", lambda _ext: driver)
    monkeypatch.setattr(
        driver, "minify_html", lambda _html: '<script src="https://outside.invalid/a.js"></script>'
    )
    output = tmp_path / "test.eext"
    with pytest.raises(ValueError, match="forbidden external URLs"):
        be.build_eext(EXT_DIR, output)
    assert not output.exists()

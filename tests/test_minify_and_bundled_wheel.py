"""Tests for JS/CSS/HTML/Python minification, embedded backend wheel bundling, and inline download."""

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
    assert "'http://127.0.0.1:49620//keep'" in out
    assert r"/^https?:\/\/(?:127\.0\.0\.1|localhost)/i" in out
    assert "line 1\n" in out and "\n    line 3" in out

    node = shutil.which("node")
    if node:
        check_js = (
            out
            + "\nconst assert = require('node:assert/strict');"
            + "assert.equal(a + b, 3);"
            + "assert.ok(re.test(url));"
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


def test_packaged_eext_minified_scripts_parse_cleanly_and_embed_wheel_under_5mb(
    tmp_path: Path,
) -> None:
    be = _load_module("_test_build_eext", EXT_DIR / "build_eext.py")

    # Create a dummy wheel to verify bundle/manifest.json + SHA-256 + 5 MB budget gate
    fake_whl = tmp_path / "eprjphys-0.4.1-py3-none-any.whl"
    with zipfile.ZipFile(fake_whl, "w", compression=zipfile.ZIP_DEFLATED) as wzf:
        wzf.writestr("eprjphys/__init__.py", "__version__ = '0.4.1'\n")
    expected_sha = hashlib.sha256(fake_whl.read_bytes()).hexdigest()

    out_eext = tmp_path / "bundled.eext"
    be.build_eext(
        EXT_DIR,
        out_eext,
        build_stamp="0.4.1+test+202612241455",
        minify=True,
        embed_wheel=fake_whl,
        embed_skills_mcp=True,
    )
    assert out_eext.is_file()
    assert out_eext.stat().st_size <= be.MAX_EEXT_SIZE_BYTES

    with zipfile.ZipFile(out_eext, "r") as zf:
        names = set(zf.namelist())
        assert "bundle/manifest.json" in names
        assert f"bundle/{fake_whl.name}" in names
        manifest = json.loads(zf.read("bundle/manifest.json").decode("utf-8"))
        assert manifest["filename"] == fake_whl.name
        assert manifest["sha256"] == expected_sha
        assert manifest["universal"] is True
        assert zf.read(f"bundle/{fake_whl.name}") == fake_whl.read_bytes()

        # Verify Skills & MCP bundle is also embedded and hash-verified
        skills_info = manifest["skills_mcp"]
        skills_arc = f"bundle/{skills_info['filename']}"
        assert skills_arc in names
        skills_raw = zf.read(skills_arc)
        assert hashlib.sha256(skills_raw).hexdigest() == skills_info["sha256"]
        with zipfile.ZipFile(Path(tmp_path / "skills_check.zip"), "w") as _:
            pass
        (tmp_path / "skills_check.zip").write_bytes(skills_raw)
        with zipfile.ZipFile(tmp_path / "skills_check.zip", "r") as szf:
            snames = set(szf.namelist())
            assert "AGENT-SETUP.md" in snames
            assert "skills/eprjphys/SKILL.md" in snames
            assert "skills/eprjphys/tool-contract.md" in snames
            assert "mcp/server.json" in snames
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
            payload = {
                "dist": zf.read("dist/index.js").decode("utf-8"),
                "task": zf.read("task_module.js").decode("utf-8"),
                "hot": zf.read("hot_update.js").decode("utf-8"),
                "inlineScripts": scripts,
            }
            payload_file = tmp_path / "scripts.json"
            payload_file.write_text(json.dumps(payload), encoding="utf-8")
            verify_node = (
                "const fs = require('node:fs'), vm = require('node:vm');"
                "const p = JSON.parse(fs.readFileSync(process.argv[1], 'utf8'));"
                "new vm.Script(p.dist, {filename:'dist/index.js'});"
                "new vm.Script(p.task, {filename:'task_module.js'});"
                "new vm.Script(p.hot, {filename:'hot_update.js'});"
                "p.inlineScripts.forEach((s, i) => new vm.Script(s, {filename:'iframe#'+i}));"
            )
            subprocess.run([node, "-e", verify_node, str(payload_file)], check=True, timeout=15)

    # Budget gate must fail-closed if max_size_bytes is exceeded
    with pytest.raises(ValueError, match="exceeds size budget"):
        be.build_eext(
            EXT_DIR,
            tmp_path / "too_small_budget.eext",
            build_stamp="0.4.0+test+202612241430",
            embed_wheel=fake_whl,
            max_size_bytes=1024,
        )


def test_panel_bundled_wheel_commands_and_ui_hook() -> None:
    engine_html = (EXT_DIR / "iframe" / "src" / "html" / "engine.html").read_text(encoding="utf-8")
    assert 'id="engineDownloadWheel"' in engine_html
    assert 'id="engineDownloadSkills"' in engine_html

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    js = (EXT_DIR / "iframe" / "src" / "js" / "core_state.js").read_text(encoding="utf-8")
    js = js[: js.index("function makeClientId()")]
    js = js.replace("__EPRJPHYS_VERSION__", "0.4.1").replace("__EPRJPHYS_BUILD_CHANNEL__", "release")
    js = js.replace("__EPRJPHYS_ATTESTATION_FP__", "0de81f3d7120800d:test")
    js += """
const assert = require('node:assert/strict');
const cmd = engineSetupCommands('http://127.0.0.1:49620', 'eprjphys-0.4.1-py3-none-any.whl');
assert.equal(cmd.install, 'uv tool install --python 3.12 --reinstall-package eprjphys ".\\\\eprjphys-0.4.1-py3-none-any.whl"');
assert.equal(cmd.pip, 'py -3.12 -m pip install ".\\\\eprjphys-0.4.1-py3-none-any.whl"');
"""
    subprocess.run([node, "-"], input=js, encoding="utf-8", check=True, timeout=10)

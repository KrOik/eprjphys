"""Exercise the published probes, demo and skill data without a Windows toolchain."""

import json
import re
import shutil
import tomllib
from pathlib import Path
from urllib.parse import unquote
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_published_skill_pages_are_reachable_with_valid_anchors():
    root = (ROOT / "skills/eprjphys").resolve()
    todo = [root / "SKILL.md"]
    reached = set()

    def slug(text):
        return re.sub(r"[^\w -]", "", text.strip().lower()).replace(" ", "-")

    while todo:
        page = todo.pop()
        if page in reached:
            continue
        reached.add(page)
        for link in re.findall(r"\]\(([^)]+)\)", page.read_text("utf-8")):
            if "://" in link or ".md" not in link:
                continue
            path, _, anchor = unquote(link).partition("#")
            target = (page.parent / path).resolve()
            assert target.is_relative_to(root) and target.is_file(), (page, link)
            if anchor:
                headings = re.findall(r"^#+[ \t]+(.+)$", target.read_text("utf-8"), re.MULTILINE)
                assert slug(anchor) in {slug(h) for h in headings}, (page, link)
            todo.append(target)
    assert reached == set(root.rglob("*.md"))


def test_hatch_wheel_preserves_nested_skill_markdown(tmp_path):
    hatch = pytest.importorskip("hatchling.builders.wheel")
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    wheel = config["tool"]["hatch"]["build"]["targets"]["wheel"]
    for src in ("pyproject.toml", "README.md", "src/eprjphys/__init__.py", *wheel["force-include"]):
        dest = tmp_path / src
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / src, dest)
    layout = tmp_path / "skills/eprjphys/layout"
    for rel in ("guide.md", "boards/guide.md", "boards/deeper/guide.md", "private.bin"):
        path = layout / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(rel.encode())
    builder = hatch.WheelBuilder(str(tmp_path))
    with ZipFile(next(builder.build(directory=str(tmp_path / "dist")))) as archive:
        prefix = "eprjphys/skills/eprjphys/layout/"
        names = [
            name.removeprefix(prefix) for name in archive.namelist() if name.startswith(prefix)
        ]
        assert sorted(names) == ["boards/deeper/guide.md", "boards/guide.md", "guide.md"]
        for name in names:
            assert archive.read(prefix + name) == name.encode()


def test_demo_path_is_usable_from_outside_the_repo(tmp_path, monkeypatch, capsys):
    from eprjphys.cli.main import main
    from eprjphys.demo import demo_board_bytes

    monkeypatch.chdir(tmp_path)
    assert main(["kit", "info", "--demo-board"]) == 0
    path = Path(capsys.readouterr().out.strip())
    assert path.is_absolute() and path.read_bytes() == demo_board_bytes()
    assert path.with_name("power-intent.yaml").is_file()
    assert not list(tmp_path.iterdir())


def test_windows_engine_includes_every_published_workflow(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    pytest.importorskip("release_shield", reason="Optional release tooling is not installed")
    from release_shield.windows_engine_adapter import _nuitka_package_data_args, _nuitka_skill_args

    sources = sorted((ROOT / "skills" / "eprjphys").rglob("*.md"))
    expected = [
        f"--include-data-files={path}=eprjphys/{path.relative_to(ROOT).as_posix()}"
        for path in sources
    ]
    assert expected and sorted(_nuitka_skill_args(ROOT)) == sorted(expected)
    assert _nuitka_package_data_args(ROOT / "src" / "eprjphys") == [
        "--include-package-data=eprjphys.demo"
    ]


def test_protected_wheel_checks_installed_probe_resources(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    build = pytest.importorskip("build_protected_wheel")

    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    stage = tmp_path / "stage"
    package, targets = build._prepare_stage(stage, config)
    assert "solvers/pad_resistance.py" in targets
    assert "mcp/routers/board.py" in targets
    assert "services/board_service.py" in targets
    resources = list(config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"].values())
    layout = [
        f"eprjphys/{path.relative_to(ROOT).as_posix()}"
        for path in (ROOT / "skills/eprjphys/layout").rglob("*.md")
    ]
    assert any("/layout/boards/" in name for name in layout)
    resources.extend(layout)
    build._write_stage_setup_py(stage, config, targets, nthreads=1)
    data = json.loads((stage / "wheel_build_config.json").read_text(encoding="utf-8"))
    assert sorted(f"eprjphys/{name}" for name in data["package_data"]) == sorted(resources)
    board = "eprjphys/demo/eprjphys_demo.epro2"
    intent = "eprjphys/demo/power-intent.yaml"
    guide = "eprjphys/skills/eprjphys/workflows/fixed-port-dc.md"
    resources.extend((board, intent))
    assert guide in resources
    assert "eprjphys/server.json" in resources
    path = tmp_path / "example.whl"

    def audit(*, missing=None, changed=None):
        with ZipFile(path, "w") as fixture:
            for name in resources:
                if name == changed:
                    fixture.writestr(name, b"stale")
                elif name != missing:
                    fixture.write(package.parent / name, arcname=name)
            fixture.writestr("eprjphys/mcp/routers/board.cp312-win_amd64.pyd", b"fixture")
        return build._audit_wheel(path, ["mcp/routers/board.py"])

    assert audit()["verified_resources"] == len(resources)
    for name in (board, intent, guide, layout[0]):
        with pytest.raises(RuntimeError, match=name):
            audit(missing=name)
    with pytest.raises(RuntimeError, match=guide):
        audit(changed=guide)

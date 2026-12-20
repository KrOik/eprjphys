"""Exercise the published probes, demo and skill data without a Windows toolchain."""

import tomllib
from pathlib import Path
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_demo_path_is_usable_from_outside_the_repo(tmp_path, monkeypatch, capsys):
    from eprjphys.cli.main import main
    from eprjphys.demo import demo_board_bytes

    monkeypatch.chdir(tmp_path)
    assert main(["kit", "about", "--demo-board"]) == 0
    path = Path(capsys.readouterr().out.strip())
    assert path.is_absolute() and path.read_bytes() == demo_board_bytes()
    assert path.with_name("power-intent.yaml").is_file()
    assert not list(tmp_path.iterdir())


def test_windows_engine_includes_every_published_workflow(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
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
    import build_protected_wheel as build

    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    stage = tmp_path / "stage"
    package, targets = build._prepare_stage(stage, config)
    assert "solvers/pad_resistance.py" in targets
    assert "mcp/routers/board.py" in targets
    assert "services/board_service.py" in targets
    resources = list(config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"].values())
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
    for name in (board, intent, guide):
        with pytest.raises(RuntimeError, match=name):
            audit(missing=name)
    with pytest.raises(RuntimeError, match=guide):
        audit(changed=guide)

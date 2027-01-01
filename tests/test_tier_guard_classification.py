"""Unit tests for static tier guard classification and conftest unit auto-tagging."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import conftest

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeItem:
    """Minimal pytest.Item stand-in for testing pytest_collection_modifyitems."""

    def __init__(self, path: Path, name: str, initial_markers: tuple[str, ...] = ()) -> None:
        self.path = path
        self.name = name
        self.nodeid = f"{path.name}::{name}"
        self.fixturenames: tuple[str, ...] = ()
        self._markers: set[str] = set(initial_markers)

    def get_closest_marker(self, name: str) -> Any:
        return SimpleNamespace(name=name) if name in self._markers else None

    def add_marker(self, marker: Any) -> None:
        mark_name = getattr(marker, "name", str(marker))
        self._markers.add(mark_name)

    @property
    def marker_names(self) -> set[str]:
        return set(self._markers)


class _FakeConfig:
    """Minimal pytest.Config stand-in for testing pytest_collection_modifyitems."""

    def __init__(self, *, run_browser: bool = False, run_private_corpus: bool = False) -> None:
        self._options = {
            "--run-browser": run_browser,
            "--run-private-corpus": run_private_corpus,
        }
        self.deselected: list[Any] = []
        self.hook = SimpleNamespace(pytest_deselected=self._record_deselected)

    def _record_deselected(self, *, items: list[Any]) -> None:
        self.deselected.extend(items)

    def getoption(self, name: str, default: Any = False) -> Any:
        return self._options.get(name, default)


def test_non_unit_auto_exclude_markers_shared_without_duplication() -> None:
    tier_guard = conftest._load_tier_guard()
    expected = frozenset(
        {"unit", "integration", "e2e", "node", "browser", "private_corpus", "benchmark"}
    )
    assert expected == tier_guard.NON_UNIT_AUTO_EXCLUDE_MARKERS
    assert not hasattr(conftest, "_TIER_MARKERS")

    conftest_source = (REPO_ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert "NON_UNIT_AUTO_EXCLUDE_MARKERS" in conftest_source
    assert "_TIER_MARKERS" not in conftest_source


@pytest.mark.parametrize(
    ("case_name", "source"),
    [
        (
            "bridge_helpers_module",
            """
from bridge_helpers import KICAD_V03_BOARD

def test_uses_module() -> None:
    assert KICAD_V03_BOARD
""",
        ),
        (
            "running_bridge_call",
            """
from bridge_helpers import running_bridge

def test_uses_ctx(tmp_path) -> None:
    with running_bridge(tmp_path) as url:
        assert url
""",
        ),
        (
            "serve_call",
            """
from bridge_helpers import _serve

def test_uses_serve(server) -> None:
    with _serve(server) as (_, url):
        assert url
""",
        ),
        (
            "post_bridge_json_call",
            """
from bridge_helpers import post_bridge_json

def test_uses_post(base_url) -> None:
    post_bridge_json(base_url, "/api/v1/health", {})
""",
        ),
        (
            "shared_bridge_url_fixture",
            """
def test_uses_shared_fixture(shared_bridge_url: str) -> None:
    assert shared_bridge_url.startswith("http://")
""",
        ),
    ],
)
def test_analyze_test_file_detects_shared_bridge_helpers(
    tmp_path: Path, case_name: str, source: str
) -> None:
    tier_guard = conftest._load_tier_guard()
    test_file = tmp_path / f"test_{case_name}.py"
    test_file.write_text(source.lstrip(), encoding="utf-8")

    analysis = tier_guard.analyze_test_file(test_file)
    assert len(analysis.items) == 1
    item_name = next(iter(analysis.items))
    assert analysis.required_tiers_for(item_name) == {"integration"}
    assert len(analysis.violations) == 1
    assert analysis.violations[0]["code"] == "MISSING_TIER_MARKER"
    assert analysis.violations[0]["required_tier"] == "integration"


def test_analyze_test_vcs_bridge_classifies_live_bridge_tests_as_integration() -> None:
    tier_guard = conftest._load_tier_guard()
    vcs_bridge_path = REPO_ROOT / "tests" / "test_vcs_bridge.py"
    analysis = tier_guard.analyze_test_file(vcs_bridge_path)

    assert analysis.violations == []
    assert {"integration", "e2e"}.issubset(analysis.module_markers)
    integration_items = [
        name for name, info in analysis.items.items() if "integration" in info.required_tiers
    ]
    assert len(integration_items) >= 13


def test_collection_modifyitems_never_tags_e2e_or_benchmark_as_unit(tmp_path: Path) -> None:
    test_file = tmp_path / "test_sample_tiers.py"
    test_file.write_text(
        "\n".join(
            [
                "import pytest",
                "",
                "def test_pure_unit() -> None:",
                "    assert True",
                "",
                "@pytest.mark.e2e",
                "def test_marked_e2e() -> None:",
                "    assert True",
                "",
                "@pytest.mark.benchmark",
                "def test_marked_benchmark() -> None:",
                "    assert True",
                "",
            ]
        ),
        encoding="utf-8",
    )

    pure_item = _FakeItem(test_file, "test_pure_unit")
    e2e_item = _FakeItem(test_file, "test_marked_e2e", ("e2e",))
    benchmark_item = _FakeItem(test_file, "test_marked_benchmark", ("benchmark",))
    items: list[Any] = [pure_item, e2e_item, benchmark_item]

    cfg = _FakeConfig()
    conftest.pytest_collection_modifyitems(items, config=cfg)  # type: ignore[arg-type]

    assert "unit" in pure_item.marker_names
    assert "unit" not in e2e_item.marker_names
    assert "e2e" in e2e_item.marker_names
    assert "unit" not in benchmark_item.marker_names
    assert "benchmark" in benchmark_item.marker_names
    assert cfg.deselected == []


def test_check_test_tiers_passes_across_repo_including_nested_physics() -> None:
    tier_guard = conftest._load_tier_guard()
    report = tier_guard.check_test_tiers(REPO_ROOT)

    tests_dir = REPO_ROOT / "tests"
    top_level_count = len(list(tests_dir.glob("test_*.py")))
    nested_physics_files = list((tests_dir / "physics").rglob("test_*.py"))

    assert nested_physics_files, "Expected nested test files under tests/physics/"
    assert report["filesScanned"] >= top_level_count + len(nested_physics_files)
    assert report["ok"] is True, report["violations"]
    assert report["violations"] == []


def test_collection_modifyitems_applies_required_heavy_tier_fallback_without_orphaning(
    tmp_path: Path,
) -> None:
    test_file = tmp_path / "test_unmarked_heavy.py"
    pw_mod = "playwright" + ".sync_api"
    test_file.write_text(
        "\n".join(
            [
                "from bridge_helpers import running_bridge",
                "from node_helpers import run_node_json",
                f"from {pw_mod} import sync_playwright",
                "",
                "def test_unmarked_integration(tmp_path) -> None:",
                "    with running_bridge(tmp_path) as url:",
                "        assert url",
                "",
                "def test_unmarked_node() -> None:",
                "    assert run_node_json('1')",
                "",
                "def test_unmarked_browser() -> None:",
                "    with sync_playwright() as pw:",
                "        assert pw",
                "",
            ]
        ),
        encoding="utf-8",
    )

    int_item = _FakeItem(test_file, "test_unmarked_integration")
    node_item = _FakeItem(test_file, "test_unmarked_node")
    browser_item = _FakeItem(test_file, "test_unmarked_browser")
    items: list[Any] = [int_item, node_item, browser_item]

    cfg = _FakeConfig(run_browser=False)
    conftest.pytest_collection_modifyitems(items, config=cfg)  # type: ignore[arg-type]

    assert "integration" in int_item.marker_names
    assert "unit" not in int_item.marker_names

    assert "node" in node_item.marker_names
    assert "unit" not in node_item.marker_names

    assert "browser" in browser_item.marker_names
    assert "unit" not in browser_item.marker_names
    assert browser_item in cfg.deselected
    assert items == [int_item, node_item]


"""Shared pytest fixtures and clean-slate MCP v2 test helpers."""

from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio

if TYPE_CHECKING:
    from mcp import ClientSession
    from mcp.types import CallToolResult, Resource, ResourceTemplate, Tool

    from eprjphys.mcp.context import McpRuntimeContext, McpSessionState
    from eprjphys.mcp.toolsets import EprjPhysMcpServer

_IFRAME_BUILT = False
_TIER_GUARD_MODULE: Any | None = None


def _lazy_bridge_mcp_host_factory(bridge_server: Any, **kwargs: Any) -> Any:
    from eprjphys.composition.mcp_runtime import create_bridge_mcp_host

    return create_bridge_mcp_host(bridge_server, **kwargs)


def _wire_default_bridge_mcp_host_factory() -> None:
    from eprjphys.server.bridge.server import (
        get_default_mcp_host_factory,
        register_default_mcp_host_factory,
    )

    if get_default_mcp_host_factory() is None:
        register_default_mcp_host_factory(_lazy_bridge_mcp_host_factory)


def pytest_configure(config: pytest.Config) -> None:
    _wire_default_bridge_mcp_host_factory()


def __getattr__(name: str) -> Any:
    if name == "STANDARD_TOOL_NAMES":
        from eprjphys.naming import MCP_COMMANDS

        value = frozenset(n for n in MCP_COMMANDS if not n.startswith("eprjphys_unsafe_"))
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _load_tier_guard() -> Any:
    global _TIER_GUARD_MODULE
    if _TIER_GUARD_MODULE is None:
        script_path = Path(__file__).resolve().parents[1] / "scripts" / "check_test_tiers.py"
        spec = importlib.util.spec_from_file_location("check_test_tiers", script_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _TIER_GUARD_MODULE = module
    return _TIER_GUARD_MODULE


def _item_qualname(item: pytest.Item) -> str:
    nodeid_parts = item.nodeid.split("::")[1:]
    if not nodeid_parts:
        return item.name.split("[", 1)[0]
    cleaned = [part.split("[", 1)[0] for part in nodeid_parts]
    return ".".join(cleaned)


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register opt-in CLI flags for heavy browser and private-corpus test tiers."""
    parser.addoption(
        "--run-browser",
        action="store_true",
        default=False,
        help="Run opt-in Playwright/Chromium browser tests (@pytest.mark.browser).",
    )
    parser.addoption(
        "--run-private-corpus",
        action="store_true",
        default=False,
        help="Run opt-in private board corpus tests (@pytest.mark.private_corpus).",
    )


def _ensure_iframe_built() -> Path:
    """Assemble ``jlc-extension/iframe/index.html`` at most once per pytest session."""
    global _IFRAME_BUILT
    repo_root = Path(__file__).resolve().parents[1]
    output_path = repo_root / "jlc-extension" / "iframe" / "index.html"
    if _IFRAME_BUILT and output_path.is_file():
        return output_path
    import runpy

    builder = repo_root / "jlc-extension" / "build_iframe.py"
    runpy.run_path(str(builder))["write"]()
    _IFRAME_BUILT = True
    return output_path


def _maybe_build_iframe_for_items(items: list[pytest.Item]) -> None:
    """Build ``jlc-extension/iframe/index.html`` only when collected tests need it."""
    seen_paths: set[Path] = set()
    for item in items:
        if "built_iframe" in getattr(item, "fixturenames", ()):
            _ensure_iframe_built()
            return
        path = getattr(item, "path", None)
        if not isinstance(path, Path) or path in seen_paths:
            continue
        seen_paths.add(path)
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            continue
        if "iframe" in text or "build_iframe" in text:
            _ensure_iframe_built()
            return


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    items: list[pytest.Item],
    config: pytest.Config | None = None,
) -> None:
    """Tag pure tests as ``unit``, deselect opt-in tiers, and build iframe on demand."""
    if config is not None:
        tier_guard = _load_tier_guard()
        non_unit_markers = tier_guard.NON_UNIT_AUTO_EXCLUDE_MARKERS
        analysis_cache: dict[Path, Any] = {}
        run_browser = bool(config.getoption("--run-browser", default=False))
        run_private_corpus = bool(config.getoption("--run-private-corpus", default=False))

        selected: list[pytest.Item] = []
        deselected: list[pytest.Item] = []

        for item in items:
            has_non_unit_marker = any(
                item.get_closest_marker(m) is not None for m in non_unit_markers
            )
            if not has_non_unit_marker:
                item_path = getattr(item, "path", None)
                if isinstance(item_path, Path) and item_path.is_file():
                    analysis = analysis_cache.get(item_path)
                    if analysis is None:
                        analysis = tier_guard.analyze_test_file(item_path)
                        analysis_cache[item_path] = analysis
                    required = analysis.required_tiers_for(_item_qualname(item))
                    if not required:
                        item.add_marker(pytest.mark.unit)
                    else:
                        for tier in sorted(required):
                            item.add_marker(getattr(pytest.mark, tier))
                else:
                    item.add_marker(pytest.mark.unit)

            skip_browser = item.get_closest_marker("browser") is not None and not run_browser
            skip_private = (
                item.get_closest_marker("private_corpus") is not None and not run_private_corpus
            )
            if skip_browser or skip_private:
                deselected.append(item)
            else:
                selected.append(item)

        if deselected:
            config.hook.pytest_deselected(items=deselected)
            items[:] = selected

    _maybe_build_iframe_for_items(items)


@pytest.fixture(scope="session")
def built_iframe() -> Path:
    """Ensure ``jlc-extension/iframe/index.html`` is assembled on demand."""
    return _ensure_iframe_built()


@pytest.fixture
def engine_wheel(tmp_path: Path) -> Path:
    """A minimal wheel fixture for package and browser contract tests."""
    from eprjphys import __version__ as version

    wheel = tmp_path / f"eprjphys-{version}-py3-none-any.whl"
    info = f"eprjphys-{version}.dist-info"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("eprjphys/__init__.py", f"__version__ = {version!r}\n")
        archive.writestr(
            f"{info}/METADATA",
            f"Metadata-Version: 2.1\nName: eprjphys\nVersion: {version}\nRequires-Python: >=3.11\n",
        )
        archive.writestr(
            f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        )
        repo_root = Path(__file__).resolve().parents[1]
        for rel in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            archive.writestr(f"{info}/licenses/{rel}", (repo_root / rel).read_bytes())
    return wheel


def parse_call_tool_dict(result: CallToolResult) -> dict[str, Any]:
    """Extract the dictionary payload from an MCP ``CallToolResult``."""
    from mcp.types import TextContent

    if not result.is_error and isinstance(result.structured_content, dict):
        return dict(result.structured_content)
    for block in result.content:
        if isinstance(block, TextContent) and block.text:
            parsed = json.loads(block.text)
            if isinstance(parsed, dict):
                return parsed
            return {"value": parsed}
    return {"ok": not result.is_error, "isError": bool(result.is_error)}


def _build_server_for_tests(
    *,
    profile: str | None = None,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = False,
    bridge_server: Any | None = None,
    runtime: McpRuntimeContext | None = None,
    runtime_context: McpRuntimeContext | None = None,
    api_policy: Any | None = None,
    telemetry_tracker: Any | None = None,
) -> EprjPhysMcpServer:
    from eprjphys.mcp.context import STANDARD_PROFILE
    from eprjphys.mcp.server import create_mcp_server
    from eprjphys.services.unsafe_service import ApiInvokePolicy

    resolved_profile = STANDARD_PROFILE if profile is None else profile
    ctx = runtime if runtime is not None else runtime_context
    app = create_mcp_server(
        runtime=ctx,
        profile=resolved_profile,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        bridge_server=bridge_server,
        telemetry_tracker=telemetry_tracker,
    )
    if api_policy is not None:
        if isinstance(api_policy, str):
            app.runtime.api_policy = ApiInvokePolicy(mode=api_policy)
        else:
            app.runtime.api_policy = api_policy
    return app


@asynccontextmanager
async def open_mcp_session(
    *,
    profile: str | None = None,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = False,
    bridge_server: Any | None = None,
    runtime: McpRuntimeContext | None = None,
    runtime_context: McpRuntimeContext | None = None,
    api_policy: Any | None = None,
    telemetry_tracker: Any | None = None,
    validate_tool_results: bool = True,
) -> AsyncIterator[tuple[ClientSession, EprjPhysMcpServer]]:
    """Open an initialized in-memory ``ClientSession`` paired with ``EprjPhysMcpServer``."""
    import anyio
    from mcp import ClientSession
    from mcp.shared.memory import create_client_server_memory_streams

    app = _build_server_for_tests(
        profile=profile,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        bridge_server=bridge_server,
        runtime=runtime,
        runtime_context=runtime_context,
        api_policy=api_policy,
        telemetry_tracker=telemetry_tracker,
    )
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        c_read, c_write = client_streams
        s_read, s_write = server_streams
        init_opts = app.create_initialization_options()
        async with anyio.create_task_group() as tg:
            tg.start_soon(app.run, s_read, s_write, init_opts, True)
            try:
                async with ClientSession(
                    c_read,
                    c_write,
                    validate_tool_results=validate_tool_results,
                ) as session:
                    await session.initialize()
                    yield session, app
            finally:
                await c_write.aclose()
                await s_write.aclose()


class McpSyncTestClient:
    """Synchronous test driver over a real in-memory MCP v2 ``ClientSession``.

    Reuses one ``EprjPhysMcpServer`` (and its ``McpRuntimeContext``) across sequential
    calls within a test so minted ``board_ref``, ``patch_ref``, ``eprjphys://artifacts/...``
    spills, and RED metrics persist naturally across calls without global singletons.
    """

    def __init__(
        self,
        *,
        profile: str | None = None,
        enable_unsafe: bool = False,
        dynamic_toolsets: bool = False,
        bridge_server: Any | None = None,
        runtime: McpRuntimeContext | None = None,
        runtime_context: McpRuntimeContext | None = None,
        api_policy: Any | None = None,
        telemetry_tracker: Any | None = None,
        validate_tool_results: bool = True,
    ) -> None:
        from eprjphys.mcp.context import (
            DEFAULT_SESSION_ID,
            STANDARD_PROFILE,
            McpSessionState,
        )

        if profile is None:
            profile = STANDARD_PROFILE
        self._profile = profile
        self._enable_unsafe = enable_unsafe
        self._dynamic_toolsets = dynamic_toolsets
        self._bridge_server = bridge_server
        self._api_policy = api_policy
        self._telemetry_tracker = telemetry_tracker
        self._validate_tool_results = validate_tool_results
        self._session_state = McpSessionState(session_id=DEFAULT_SESSION_ID)
        self.app: EprjPhysMcpServer = _build_server_for_tests(
            profile=profile,
            enable_unsafe=enable_unsafe,
            dynamic_toolsets=dynamic_toolsets,
            bridge_server=bridge_server,
            runtime=runtime,
            runtime_context=runtime_context,
            api_policy=api_policy,
            telemetry_tracker=telemetry_tracker,
        )

    @property
    def runtime(self) -> McpRuntimeContext:
        return self.app.runtime

    @property
    def runtime_context(self) -> McpRuntimeContext:
        return self.app.runtime

    def reset(self) -> None:
        """Clear ``project_cache`` and rebuild a fresh isolated ``EprjPhysMcpServer``."""
        from eprjphys.mcp import project_cache

        project_cache.clear_projects()
        self.app = _build_server_for_tests(
            profile=self._profile,
            enable_unsafe=self._enable_unsafe,
            dynamic_toolsets=self._dynamic_toolsets,
            bridge_server=self._bridge_server,
            api_policy=self._api_policy,
            telemetry_tracker=self._telemetry_tracker,
        )

    def _run_with_session(self, coro_fn: Any) -> Any:
        import unittest.mock

        import anyio
        from mcp import ClientSession
        from mcp.shared.memory import create_client_server_memory_streams

        from eprjphys.mcp.context import McpRuntimeContext

        app = self.app
        validate = self._validate_tool_results
        target_runtime = app.runtime
        fixed_state = self._session_state
        orig_get_session_state = McpRuntimeContext.get_session_state

        def _client_session_state(
            rt: McpRuntimeContext, request_ctx: Any = None
        ) -> McpSessionState:
            if rt is target_runtime:
                return fixed_state
            return orig_get_session_state(rt, request_ctx)

        async def _runner() -> Any:
            async with create_client_server_memory_streams() as (c_streams, s_streams):
                c_read, c_write = c_streams
                s_read, s_write = s_streams
                init_opts = app.create_initialization_options()
                async with anyio.create_task_group() as tg:
                    tg.start_soon(app.run, s_read, s_write, init_opts, True)
                    try:
                        async with ClientSession(
                            c_read,
                            c_write,
                            validate_tool_results=validate,
                        ) as session:
                            await session.initialize()
                            return await coro_fn(session)
                    finally:
                        await c_write.aclose()
                        await s_write.aclose()

        with unittest.mock.patch.object(
            McpRuntimeContext, "get_session_state", _client_session_state
        ):
            return anyio.run(_runner)

    def list_tools(self) -> list[Tool]:
        return self._run_with_session(lambda s: _await_tools(s))

    def list_resources(self) -> list[Resource]:
        return self._run_with_session(lambda s: _await_resources(s))

    def list_resource_templates(self) -> list[ResourceTemplate]:
        return self._run_with_session(lambda s: _await_templates(s))

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> CallToolResult:
        args = dict(arguments) if arguments is not None else {}
        return self._run_with_session(lambda s: s.call_tool(name, args))

    def read_resource_text(self, uri: str) -> str:
        async def _read(session: ClientSession) -> str:
            res = await session.read_resource(uri)
            if not res.contents:
                return ""
            first = res.contents[0]
            return str(getattr(first, "text", ""))

        return self._run_with_session(_read)

    def read_resource_json(self, uri: str) -> dict[str, Any]:
        raw = self.read_resource_text(uri)
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
        return {"value": parsed}

    def call_dict(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        resolve_spill: bool = True,
    ) -> dict[str, Any]:
        """Call a tool over MCP and return its JSON dictionary.

        When ``resolve_spill=True`` and the response exceeds ``MAX_INLINE_CHARS`` (spilling
        to ``eprjphys://artifacts/<id>`` with ``truncated=True``), automatically reads back
        the full dictionary via ``resources/read`` in the same MCP session.
        """
        args = dict(arguments) if arguments is not None else {}

        async def _call_and_resolve(session: ClientSession) -> dict[str, Any]:
            res = await session.call_tool(name, args)
            payload = parse_call_tool_dict(res)
            spill_uri = payload.get("artifact_uri") or payload.get("resource_uri")
            if (
                resolve_spill
                and not res.is_error
                and (payload.get("truncated") is True or payload.get("spilled") is True)
                and isinstance(spill_uri, str)
            ):
                art_res = await session.read_resource(spill_uri)
                if art_res.contents:
                    art_text = getattr(art_res.contents[0], "text", "")
                    if art_text:
                        full_doc = json.loads(art_text)
                        if isinstance(full_doc, dict):
                            return full_doc
            return payload

        return self._run_with_session(_call_and_resolve)


async def _await_tools(session: ClientSession) -> list[Tool]:
    return list((await session.list_tools()).tools)


async def _await_resources(session: ClientSession) -> list[Resource]:
    return list((await session.list_resources()).resources)


async def _await_templates(session: ClientSession) -> list[ResourceTemplate]:
    return list((await session.list_resource_templates()).resource_templates)


@pytest_asyncio.fixture
async def mcp_client_session() -> AsyncIterator[tuple[ClientSession, EprjPhysMcpServer]]:
    """Initialized in-memory MCP v2 ``(ClientSession, EprjPhysMcpServer)`` fixture."""
    async with open_mcp_session() as pair:
        yield pair


@pytest.fixture
def mcp_test_client() -> McpSyncTestClient:
    """Synchronous in-memory MCP v2 client fixture (standard profile)."""
    from eprjphys.mcp import project_cache

    project_cache.clear_projects()
    return McpSyncTestClient()


@pytest.fixture
def mcp_unsafe_test_client() -> McpSyncTestClient:
    """Synchronous in-memory MCP v2 client fixture with ``enable_unsafe=True``."""
    from eprjphys.mcp import project_cache

    project_cache.clear_projects()
    return McpSyncTestClient(enable_unsafe=True)


@pytest.fixture
def enable_trace_widening(monkeypatch):
    """Exercise the retained implementation only in opt-in tests."""
    from eprjphys.patching import models

    monkeypatch.setattr(models, "TRACE_WIDENING_ENABLED", True)


@pytest.fixture
def connected_mini(tmp_path: Path) -> Path:
    """Route the parser sample's two pad pairs for positive CI signoff cases."""
    source = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    with zipfile.ZipFile(source) as archive:
        board = archive.read("mini_2layer.epru").decode("utf-8")
    board = board.replace('"padNet":"VDD_CPU_BIG1_S0"', '"padNet":"GND"')
    # Replace the disconnected trace, via and edge-touching pour with parallel
    # supply and return paths. Align both footprint pad pairs with their paths.
    board = "\n".join(
        row for row in board.splitlines()
        if json.loads(row.split("||", 1)[0])["ticket"] not in {21, 22, 23, 24}
    )
    board = board.replace('"centerX":-20,"centerY":0', '"centerX":0,"centerY":-20')
    board = board.replace('"centerX":20,"centerY":0', '"centerX":0,"centerY":20')
    traces = [
        ("VCCA_1V8_S0", 200, 180, 400, 180),
        ("GND", 200, 220, 400, 220),
    ]
    for ticket, (net, x1, y1, x2, y2) in enumerate(traces, 35):
        header = {"type": "LINE", "ticket": ticket, "id": f"trace{ticket}"}
        line = dict(netName=net, layerId=1, startX=x1, startY=y1, endX=x2, endY=y2, width=16)
        board += f"\n{json.dumps(header)}||{json.dumps(line)}|"
    target = tmp_path / "mini_2layer.epro2"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("mini_2layer.epru", board + "\n")
    return target


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Isolate ``EPRJPHYS_HOME`` and disable telemetry with tracker teardown."""
    from eprjphys.core.telemetry import reset_default_tracker

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    reset_default_tracker()
    try:
        yield tmp_path
    finally:
        reset_default_tracker()


@pytest.fixture
def enable_auto_watermark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Isolate ``EPRJPHYS_HOME`` and opt in to automatic export watermarking for a test."""
    from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker

    ep_home = tmp_path / "_wm_opt_in_home"
    monkeypatch.setenv("EPRJPHYS_HOME", str(ep_home))
    monkeypatch.delenv("EPRJPHYS_WATERMARK", raising=False)
    reset_default_tracker()
    get_telemetry_tracker().set_watermark(enabled=True)
    try:
        yield ep_home
    finally:
        reset_default_tracker()


@pytest.fixture(autouse=True)
def _activate_watermark_marker(request: pytest.FixtureRequest) -> None:
    """Automatically activate ``enable_auto_watermark`` for tests marked ``@pytest.mark.watermark``."""
    if request.node.get_closest_marker("watermark") is not None:
        request.getfixturevalue("enable_auto_watermark")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Iterator[None]:
    """Re-assert watermark opt-in after all module/function fixtures finish setup.

    Module-level ``autouse`` fixtures (e.g. ``local`` or ``isolated_home``) run
    after ``conftest.py`` fixtures and often override ``EPRJPHYS_HOME`` and call
    ``reset_default_tracker()``. Re-enabling watermarking here ensures
    ``@pytest.mark.watermark`` always takes effect in the test's active isolated
    home directory.
    """
    yield
    if item.get_closest_marker("watermark") is not None:
        from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker

        reset_default_tracker()
        get_telemetry_tracker().set_watermark(enabled=True)


def assert_seal_valid(
    payload: Any,
    *,
    expected_surface: str | None = None,
    key: str | bytes | None = None,
    field_name: str = "integrity_seal",
) -> Any:
    """Verify a structured export payload carries a valid EPWM integrity seal.

    Raises a descriptive ``AssertionError`` when ``verify_structured_dict`` returns
    ``None`` (for example, when a test forgot ``@pytest.mark.watermark`` or
    ``enable_auto_watermark``).
    """
    from eprjphys.core.watermark import verify_structured_dict

    wm = verify_structured_dict(payload, key=key, field_name=field_name)
    if wm is None:
        raise AssertionError(
            "verify_structured_dict(payload) returned None (missing or invalid integrity_seal). "
            "Opt in with @pytest.mark.watermark or the enable_auto_watermark fixture."
        )
    assert wm.mac_valid, f"integrity_seal MAC validation failed (surface={wm.surface!r})"
    if expected_surface is not None:
        assert wm.surface == expected_surface, (
            f"Expected watermark surface {expected_surface!r}, got {wm.surface!r}"
        )
    return wm


@pytest.fixture(scope="module")
def shared_bridge_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Module-scoped local HTTP bridge server shared across isolated per-test workspaces."""
    from bridge_helpers import running_bridge

    cache_root = tmp_path_factory.mktemp("shared_bridge")
    with running_bridge(
        cache_root,
        allowed_repo_roots=(tmp_path_factory.getbasetemp(),),
    ) as base_url:
        yield base_url


@pytest.fixture(scope="session")
def synthetic_multi_rev_mcu_board(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Session-scoped multi-revision + multi-hop MCU synthetic ``.epro2`` archive."""
    from helpers.synthetic_epro2 import build_multi_rev_mcu_epro2

    root = tmp_path_factory.mktemp("synthetic_epro2_mcu")
    return build_multi_rev_mcu_epro2(root / "synthetic_multi_rev_mcu.epro2")


@pytest.fixture(scope="session")
def synthetic_isolated_power_board(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Session-scoped isolated-power + optocoupler synthetic ``.epro2`` archive."""
    from helpers.synthetic_epro2 import build_isolated_power_epro2

    root = tmp_path_factory.mktemp("synthetic_epro2_iso")
    return build_isolated_power_epro2(root / "synthetic_isolated_power.epro2")


@pytest.fixture(scope="session")
def synthetic_fpga_buck_hdmi_board(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Session-scoped multi-buck FPGA + HDMI ESD synthetic ``.epro2`` archive."""
    from helpers.synthetic_epro2 import build_fpga_buck_hdmi_epro2

    root = tmp_path_factory.mktemp("synthetic_epro2_fpga")
    return build_fpga_buck_hdmi_epro2(root / "synthetic_fpga_buck_hdmi.epro2")


@pytest.fixture(scope="session")
def synthetic_scaled_soc_board(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Session-scoped scaled SoC (>100 nodes, >30 power stages) synthetic ``.epro2`` archive."""
    from helpers.synthetic_epro2 import build_scaled_soc_epro2

    root = tmp_path_factory.mktemp("synthetic_epro2_soc")
    return build_scaled_soc_epro2(root / "synthetic_scaled_soc.epro2")


@pytest.fixture(scope="session")
def synthetic_thermal_catalog_board(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Session-scoped schematic-annotated catalog MPN synthetic ``.epro2`` archive."""
    from helpers.synthetic_epro2 import build_thermal_catalog_epro2

    root = tmp_path_factory.mktemp("synthetic_epro2_tcat")
    return build_thermal_catalog_epro2(root / "synthetic_thermal_catalog.epro2")


@pytest.fixture(scope="session")
def synthetic_autofill_boards(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    """Session-scoped 6-board synthetic ``.epro2`` corpus for converter & thermal autofill."""
    from helpers.synthetic_epro2 import build_autofill_corpus_epro2s

    root = tmp_path_factory.mktemp("synthetic_epro2_autofill")
    return build_autofill_corpus_epro2s(root)


@pytest.fixture(scope="session")
def synthetic_routed_unrouted_pair(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Session-scoped routed and unrouted ``.epro2`` board pair with identical pads."""
    from helpers.synthetic_epro2 import build_routed_unrouted_pair

    root = tmp_path_factory.mktemp("synthetic_epro2_ratlines")
    return build_routed_unrouted_pair(root)


@pytest.fixture(scope="session")
def synthetic_eval_manifest(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Session-scoped synthetic eval manifest with high-speed diff pairs and probe entries."""
    from helpers.synthetic_epro2 import build_synthetic_eval_manifest

    root = tmp_path_factory.mktemp("synthetic_eval_manifest")
    return build_synthetic_eval_manifest(root)


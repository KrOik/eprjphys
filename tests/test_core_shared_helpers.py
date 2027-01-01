"""Unit tests for consolidated core shared helpers and CLI lazy-attribute resolution."""

from __future__ import annotations

import argparse
import importlib
import os
import re
from pathlib import Path
from typing import Any

import pytest

from eprjphys.cli import common as cli_common
from eprjphys.core import atomic_io, dispatch, primitives, stdio_args
from eprjphys.mcp import arguments as mcp_arguments
from eprjphys.orchestration import analysis as orchestration_analysis
from eprjphys.services import pipeline_dispatch


class TestStdioArgs:
    def test_reexports_are_identical(self) -> None:
        assert cli_common.UNSAFE_HELP == stdio_args.UNSAFE_HELP
        assert mcp_arguments.UNSAFE_HELP == stdio_args.UNSAFE_HELP
        assert cli_common.boolean_flag is stdio_args.boolean_flag
        assert mcp_arguments.boolean_flag is stdio_args.boolean_flag
        assert cli_common.add_boolean_flag is stdio_args.add_boolean_flag
        assert mcp_arguments.add_boolean_flag is stdio_args.add_boolean_flag
        assert cli_common.add_stdio_options is stdio_args.add_stdio_options
        assert mcp_arguments.add_stdio_options is stdio_args.add_stdio_options
        assert cli_common.resolve_dynamic is stdio_args.resolve_dynamic
        assert mcp_arguments.resolve_dynamic is stdio_args.resolve_dynamic

    def test_cli_and_mcp_stdio_help_match_exactly(self) -> None:
        cli_parser = argparse.ArgumentParser(prog="eprjphys-test")
        cli_common.add_stdio_options(cli_parser)
        mcp_parser = argparse.ArgumentParser(prog="eprjphys-test")
        mcp_arguments.add_stdio_options(mcp_parser)

        cli_help = cli_parser.format_help()
        mcp_help = mcp_parser.format_help()
        assert cli_help == mcp_help
        assert "--profile" in cli_help
        assert "--dynamic-toolsets" in cli_help
        assert "--enable-unsafe" in cli_help
        assert (
            "Load toolsets on demand (standard profile default). Set false for a static catalog."
            in " ".join(cli_help.split())
        )

    def test_boolean_flag_and_resolve_dynamic(self) -> None:
        assert stdio_args.boolean_flag("true") is True
        assert stdio_args.boolean_flag("FALSE") is False
        with pytest.raises(argparse.ArgumentTypeError):
            stdio_args.boolean_flag("yes")

        assert stdio_args.resolve_dynamic("standard", None) is True
        assert stdio_args.resolve_dynamic("standard", False) is False
        assert stdio_args.resolve_dynamic("pcb-probes", None) is False
        assert stdio_args.resolve_dynamic("pcb-probes", False) is False
        with pytest.raises(ValueError, match="pcb-probes"):
            stdio_args.resolve_dynamic("pcb-probes", True)


class TestDispatch:
    def test_fixed_signature_filters_unknown_kwargs(self) -> None:
        def target(a: int, b: str | None = None) -> tuple[int, str | None]:
            return (a, b)

        assert dispatch.call_supported(target, 1, b=None, extra="ignored") == (1, None)
        assert dispatch.call_supported(
            target, 1, drop_none_for_varkw=True, b=None, extra="ignored"
        ) == (1, None)

    def test_varkw_drop_none_false_forwards_all_kwargs(self) -> None:
        def target(a: int, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            return (a, kwargs)

        assert dispatch.call_supported(
            target, 1, drop_none_for_varkw=False, keep="x", drop_me=None
        ) == (1, {"keep": "x", "drop_me": None})

    def test_varkw_drop_none_true_drops_only_unspecified_none(self) -> None:
        def target(a: int, explicit: Any = "default", **kwargs: Any) -> tuple[int, Any, dict[str, Any]]:
            return (a, explicit, kwargs)

        assert dispatch.call_supported(
            target, 1, drop_none_for_varkw=True, explicit=None, keep="x", drop_me=None
        ) == (1, None, {"keep": "x"})

    def test_service_and_orchestration_wrappers_preserve_policies(self) -> None:
        def target(explicit: Any = "default", **kwargs: Any) -> tuple[Any, dict[str, Any]]:
            return (explicit, kwargs)

        # services/pipeline_dispatch.py drops None for unspecified **kwargs
        assert pipeline_dispatch.call_supported(
            target, explicit=None, keep=1, extra_none=None
        ) == (None, {"keep": 1})

        # orchestration/analysis.py forwards None for **kwargs unchanged
        assert orchestration_analysis._call_with_supported_kwargs(
            target, explicit=None, keep=1, extra_none=None
        ) == (None, {"keep": 1, "extra_none": None})


class TestAtomicIo:
    def test_atomic_write_bytes_with_temp_prefix(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        seen_prefixes: list[str] = []
        real_ntf = atomic_io.tempfile.NamedTemporaryFile

        def spy_ntf(*args: Any, **kwargs: Any) -> Any:
            seen_prefixes.append(str(kwargs.get("prefix")))
            return real_ntf(*args, **kwargs)

        monkeypatch.setattr(atomic_io.tempfile, "NamedTemporaryFile", spy_ntf)
        target = tmp_path / "nested" / "manifest.json"
        atomic_io.atomic_write_bytes(target, b'{"ok":true}', temp_prefix="manifest")
        assert target.read_bytes() == b'{"ok":true}'
        assert seen_prefixes == ["manifest-"]

    def test_atomic_write_bytes_ignore_fsync_oserror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def failing_fsync(_fd: int) -> None:
            raise OSError("fsync unsupported")

        monkeypatch.setattr(atomic_io.os, "fsync", failing_fsync)
        target = tmp_path / "data.bin"

        with pytest.raises(OSError, match="fsync unsupported"):
            atomic_io.atomic_write_bytes(target, b"abc", ignore_fsync_oserror=False)
        assert not target.exists()

        atomic_io.atomic_write_bytes(target, b"abc", ignore_fsync_oserror=True)
        assert target.read_bytes() == b"abc"

    def test_atomic_write_bytes_retries_windows_rename_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        attempts = {"count": 0}
        real_replace = os.replace

        def flaky_replace(src: Any, dst: Any) -> None:
            attempts["count"] += 1
            if attempts["count"] == 1:
                err = OSError("sharing violation")
                err.winerror = 32  # type: ignore[attr-defined]
                raise err
            real_replace(src, dst)

        monkeypatch.setattr(atomic_io.os, "replace", flaky_replace)
        monkeypatch.setattr(atomic_io.time, "sleep", lambda _delay: None)

        target = tmp_path / "retry.bin"
        atomic_io.atomic_write_bytes(target, b"payload", temp_prefix="bundle")
        assert target.read_bytes() == b"payload"
        assert attempts["count"] == 2


class TestPrimitives:
    def test_utc_iso_now_format(self) -> None:
        ts = primitives.utc_iso_now()
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", ts)

    def test_normalize_optional_str(self) -> None:
        assert primitives.normalize_optional_str(None) is None
        assert primitives.normalize_optional_str("") is None
        assert primitives.normalize_optional_str("   \t\n ") is None
        assert primitives.normalize_optional_str("  abc  ") == "abc"
        assert primitives.normalize_optional_str(42) == "42"


class TestCliLazyAttr:
    def test_resolve_lazy_attr_caches_and_honors_overrides(self) -> None:
        mod_globals: dict[str, Any] = {"__name__": "fake.mod"}
        lazy_map = {"json_mod": ("json", None), "dumps_fn": ("json", "dumps")}

        resolved = cli_common.resolve_lazy_attr("dumps_fn", mod_globals, lazy_map)
        assert callable(resolved)
        assert mod_globals["dumps_fn"] is resolved

        sentinel = object()
        mod_globals["dumps_fn"] = sentinel
        assert cli_common.resolve_lazy_attr("dumps_fn", mod_globals, lazy_map) is sentinel

        with pytest.raises(AttributeError, match="fake.mod.*missing"):
            cli_common.resolve_lazy_attr("missing", mod_globals, lazy_map)

    @pytest.mark.parametrize(
        "module_name",
        [
            "eprjphys.cli.main",
            "eprjphys.cli.board_studies",
            "eprjphys.cli.live_commands",
            "eprjphys.cli.integrity",
            "eprjphys.cli.shared_engine",
        ],
    )
    def test_cli_modules_expose_lazy_attrs_in_dir_and_raise_on_unknown(
        self, module_name: str
    ) -> None:
        mod = importlib.import_module(module_name)
        dir_entries = set(dir(mod))
        for key in mod._LAZY_ATTRS:
            assert key in dir_entries
        with pytest.raises(AttributeError):
            _ = mod.__definitely_missing_lazy_attr__

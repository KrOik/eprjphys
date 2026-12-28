"""Regression tests for critical git-related bugs in repository and build tooling.

All git operations run strictly inside temporary directories and never mutate the
workspace repository.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from eprjphys.server import build_info, release_trust


def _load_script_module(name: str, rel_path: str) -> Any:
    script_path = Path(__file__).resolve().parents[1] / rel_path
    spec = importlib.util.spec_from_file_location(name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _init_temp_git_repo(
    repo_dir: Path,
    *,
    object_format: str | None = None,
    quotepath: bool = True,
) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    init_cmd = ["git", "init", "-b", "main"]
    if object_format:
        init_cmd.extend(["--object-format", object_format])
    subprocess.run(init_cmd, cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "--local", "user.name", "Test Bot"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "--local", "user.email", "test@example.com"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "--local", "core.quotepath", "true" if quotepath else "false"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )


# ---------------------------------------------------------------------------
# 1. build_info.py & release_trust.py
# ---------------------------------------------------------------------------


def test_build_info_accepts_sha256_env_and_sha256_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha256_commit = "a1b2c3d4e5f60718293a4b5c6d7e8f90" * 2
    assert len(sha256_commit) == 64

    monkeypatch.setenv(build_info.GIT_COMMIT_ENV, sha256_commit)
    assert build_info.get_git_short_hash(tmp_path) == sha256_commit[:7]

    monkeypatch.delenv(build_info.GIT_COMMIT_ENV, raising=False)
    repo = tmp_path / "sha256_repo"
    _init_temp_git_repo(repo, object_format="sha256")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    short_hash = build_info.get_git_short_hash(repo)
    assert short_hash != build_info.NOGIT_LABEL
    assert len(short_hash) >= 7

    # Passing a file path instead of a directory returns 'nogit' without error.
    assert build_info.get_git_short_hash(repo / "README.md") == build_info.NOGIT_LABEL


def test_build_info_utf8_branch_detached_head_and_missing_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(build_info.GIT_COMMIT_ENV, raising=False)
    repo = tmp_path / "utf8_repo"
    _init_temp_git_repo(repo, quotepath=False)
    (repo / "初始.txt").write_text("ok\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "checkout", "-b", "功能-测试"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "未跟踪中文.txt").write_text("dirty\n", encoding="utf-8")

    rev = build_info.detect_git_revision(repo)
    assert rev is not None
    assert rev["branch"] == "功能-测试"
    assert rev["dirty"] is True

    # Detached HEAD must not crash.
    subprocess.run(
        ["git", "checkout", "--detach", "HEAD"], cwd=repo, check=True, capture_output=True
    )
    detached = build_info.detect_git_revision(repo)
    assert detached is not None
    assert detached["branch"] == "HEAD"

    # Missing git binary returns NOGIT_LABEL / None cleanly.
    def _raise_missing(*_args: Any, **_kwargs: Any) -> Any:
        raise FileNotFoundError("git not found")

    monkeypatch.setattr(build_info.subprocess, "run", _raise_missing)
    assert build_info.get_git_short_hash(repo) == build_info.NOGIT_LABEL
    assert build_info.detect_git_revision(repo) is None


def test_build_info_passes_utf8_replace_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(build_info.GIT_COMMIT_ENV, raising=False)
    seen_kwargs: list[dict[str, Any]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_kwargs.append(kwargs)
        if "--short" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="1a2b3c4\n", stderr="")
        if "--abbrev-ref" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(build_info.subprocess, "run", _fake_run)
    assert build_info.get_git_short_hash(tmp_path) == "1a2b3c4"
    assert build_info.detect_git_revision(tmp_path) is not None
    assert len(seen_kwargs) == 4
    for kw in seen_kwargs:
        assert kw.get("encoding") == "utf-8"
        assert kw.get("errors") == "replace"
        assert kw.get("stdin") == subprocess.DEVNULL


def test_release_trust_shallow_file_path_does_not_raise_index_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(release_trust.RELEASE_PRIVATE_KEY_ENV, raising=False)
    shallow_path = "C:/release_trust.py" if sys.platform == "win32" else "/release_trust.py"
    monkeypatch.setattr(release_trust, "__file__", shallow_path)
    # Should return None (not crash with IndexError on parents[3]).
    assert release_trust.resolve_local_private_key_path() is None


# ---------------------------------------------------------------------------
# 2. scripts/check_repo_hygiene.py
# ---------------------------------------------------------------------------


def test_hygiene_catches_non_ascii_forbidden_files_under_quotepath(tmp_path: Path) -> None:
    hygiene = _load_script_module("check_repo_hygiene_test", "scripts/check_repo_hygiene.py")
    repo = tmp_path / "hygiene_repo"
    _init_temp_git_repo(repo, quotepath=True)

    (repo / ".local").mkdir()
    (repo / ".local" / "秘密.txt").write_text("secret\n", encoding="utf-8")
    (repo / "中文板子.eprj3").write_text("eda\n", encoding="utf-8")
    (repo / "私钥.pem").write_text("pem\n", encoding="utf-8")
    (repo / "敏感文档.txt").write_text("LM_LICENSE" + "_FILE=/opt/lic\n", encoding="utf-8")

    subprocess.run(["git", "add", "-f", "-A"], cwd=repo, check=True, capture_output=True)

    staged = hygiene._git_files(repo, staged=True)
    assert ".local/秘密.txt" in staged  # layout: allow-local-path
    assert "中文板子.eprj3" in staged
    assert "私钥.pem" in staged
    assert "敏感文档.txt" in staged

    violations = hygiene.check_paths(repo, staged)
    joined = "\n".join(violations)
    assert "[FORBIDDEN_DIR] .local/秘密.txt" in joined
    assert "[PRIVATE_EDA] 中文板子.eprj3" in joined
    assert "[FORBIDDEN_SECRET] 私钥.pem" in joined
    assert "[SENSITIVE_CONTENT] 敏感文档.txt" in joined


def test_hygiene_missing_git_fails_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hygiene = _load_script_module("check_repo_hygiene_test", "scripts/check_repo_hygiene.py")

    def _raise_missing(*_args: Any, **_kwargs: Any) -> Any:
        raise FileNotFoundError("git missing")

    monkeypatch.setattr(hygiene.subprocess, "run", _raise_missing)
    with pytest.raises(RuntimeError, match="git executable not found"):
        hygiene._git_files(tmp_path, staged=False)

    assert hygiene.main(["--repo", str(tmp_path), "--tracked"]) == 1


# ---------------------------------------------------------------------------
# 3. scripts/ota_publish.py
# ---------------------------------------------------------------------------


def test_ota_publish_upload_uses_separator_utf8_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ota_mod = _load_script_module("ota_publish_test", "scripts/ota_publish.py")
    (tmp_path / "manifest.json").write_text("{}\n", encoding="utf-8")

    monkeypatch.setattr(ota_mod.shutil, "which", lambda _name: "gh")
    captured: dict[str, Any] = {}

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(ota_mod.subprocess, "run", _fake_run)
    uploaded = ota_mod.upload_to_github_release(
        out_dir=tmp_path, tag="v0.1.0", repo="KrOik/eprjphys"
    )
    assert uploaded == ["manifest.json"]
    cmd = captured["cmd"]
    assert cmd.index("--clobber") < cmd.index("--")
    assert cmd.index("--repo") < cmd.index("--")
    assert cmd[cmd.index("--") + 1] == "v0.1.0"
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"
    assert captured["kwargs"]["timeout"] == 120
    assert captured["kwargs"]["stdin"] == subprocess.DEVNULL

    def _raise_timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="gh", timeout=120)

    monkeypatch.setattr(ota_mod.subprocess, "run", _raise_timeout)
    with pytest.raises(RuntimeError, match="timed out"):
        ota_mod.upload_to_github_release(out_dir=tmp_path, tag="v0.1.0")

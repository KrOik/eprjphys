"""Regression tests for critical git-related bugs in repository and build tooling.

All git operations run strictly inside temporary directories and never mutate the
workspace repository.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from eprjphys.server import build_info, release_trust
from script_loader import load_script_module

REPO_ROOT = Path(__file__).resolve().parents[1]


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
    repo = tmp_path / "hygiene_repo"
    _init_temp_git_repo(repo, quotepath=True)

    (repo / ".local").mkdir()
    (repo / ".local" / "秘密.txt").write_text("secret\n", encoding="utf-8")
    (repo / "中文板子.eprj3").write_text("eda\n", encoding="utf-8")
    (repo / "私钥.pem").write_text("pem\n", encoding="utf-8")
    (repo / "敏感文档.txt").write_text("LM_LICENSE" + "_FILE=/opt/lic\n", encoding="utf-8")

    subprocess.run(["git", "add", "-f", "-A"], cwd=repo, check=True, capture_output=True)

    with load_script_module(
        REPO_ROOT / "scripts" / "check_repo_hygiene.py", module_name="check_repo_hygiene_test"
    ) as hygiene:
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
    with load_script_module(
        REPO_ROOT / "scripts" / "check_repo_hygiene.py", module_name="check_repo_hygiene_test"
    ) as hygiene:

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
    (tmp_path / "manifest.json").write_text("{}\n", encoding="utf-8")

    with load_script_module(
        REPO_ROOT / "scripts" / "ota_publish.py", module_name="ota_publish_test"
    ) as ota_mod:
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


# ---------------------------------------------------------------------------
# 4. Test harness AST hygiene (no unguarded sys.path / sys.modules mutations)
# ---------------------------------------------------------------------------


def _is_sys_attr(node: ast.AST, attr: str) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == attr
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _is_sys_path_insert_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "insert"
        and _is_sys_attr(node.func.value, "path")
    )


def _is_sys_modules_subscript(node: ast.AST) -> bool:
    return isinstance(node, ast.Subscript) and _is_sys_attr(node.value, "modules")


def _body_touches_sys_attr(stmts: list[ast.stmt], attr: str) -> bool:
    return any(_is_sys_attr(sub, attr) for stmt in stmts for sub in ast.walk(stmt))


def _collect_unguarded_import_mutations(tree: ast.Module) -> list[tuple[int, str]]:
    """Return ``(lineno, reason)`` for unguarded ``sys.path.insert`` or ``sys.modules[...]=``."""
    violations: list[tuple[int, str]] = []

    def _scan_block(stmts: list[ast.stmt]) -> None:
        for idx, stmt in enumerate(stmts):
            next_stmt = stmts[idx + 1] if idx + 1 < len(stmts) else None
            has_path_finally = (
                isinstance(next_stmt, ast.Try)
                and bool(next_stmt.finalbody)
                and _body_touches_sys_attr(next_stmt.finalbody, "path")
            )
            has_modules_finally = (
                isinstance(next_stmt, ast.Try)
                and bool(next_stmt.finalbody)
                and _body_touches_sys_attr(next_stmt.finalbody, "modules")
            )

            # Check direct expressions/assignments in this statement (not nested blocks).
            if isinstance(stmt, ast.Expr) and _is_sys_path_insert_call(stmt.value):
                if not has_path_finally:
                    violations.append((stmt.lineno, "unguarded sys.path.insert(...)"))
            elif isinstance(stmt, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                if any(_is_sys_modules_subscript(t) for t in targets) and not has_modules_finally:
                    violations.append((stmt.lineno, "unguarded sys.modules[...] assignment"))

            # Recurse into child statement blocks.
            for field in ("body", "orelse", "finalbody"):
                child = getattr(stmt, field, None)
                if isinstance(child, list) and child and isinstance(child[0], ast.stmt):
                    _scan_block(child)
            if isinstance(stmt, ast.Try):
                for handler in stmt.handlers:
                    _scan_block(handler.body)

    _scan_block(tree.body)
    return violations


def test_no_unguarded_sys_path_or_sys_modules_mutations_in_tests() -> None:
    """All tests/**/test_*.py files must use script_loader or try/finally for import state."""
    tests_dir = REPO_ROOT / "tests"
    found: list[str] = []
    for file_path in sorted(tests_dir.rglob("test_*.py")):
        source = file_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=file_path.as_posix())
        for lineno, reason in _collect_unguarded_import_mutations(tree):
            rel = file_path.relative_to(REPO_ROOT).as_posix()
            found.append(f"{rel}:{lineno}: {reason}")
    assert found == [], "Unguarded global import mutations in test modules:\n" + "\n".join(found)

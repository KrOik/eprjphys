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
    assert ".local/秘密.txt" in staged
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
# 3. scripts/release_shield/sync_public_repo.py & config.py
# ---------------------------------------------------------------------------


def test_sync_public_repo_strips_git_dir_env_and_handles_missing_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync_mod = _load_script_module(
        "sync_public_repo_test", "scripts/release_shield/sync_public_repo.py"
    )

    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    _init_temp_git_repo(repo_a)
    _init_temp_git_repo(repo_b)

    # Even if GIT_DIR / GIT_WORK_TREE point to repo_a, _run_git(repo_b, ...) MUST stay in repo_b.
    monkeypatch.setenv("GIT_DIR", str(repo_a / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo_a))
    top = sync_mod._run_git(repo_b, ["rev-parse", "--show-toplevel"])
    assert Path(top.stdout.strip()).resolve() == repo_b.resolve()

    # Missing git binary handled cleanly for check=False and check=True.
    def _raise_missing(*_args: Any, **_kwargs: Any) -> Any:
        raise FileNotFoundError("git missing")

    monkeypatch.setattr(sync_mod.subprocess, "run", _raise_missing)
    proc = sync_mod._run_git(repo_b, ["status"], check=False)
    assert proc.returncode == 127
    with pytest.raises(RuntimeError, match="git executable not found"):
        sync_mod._run_git(repo_b, ["status"], check=True)


def test_sync_public_repo_refuses_mutating_source_repo_and_gitdir_pointer(
    tmp_path: Path,
) -> None:
    cfg_mod = _load_script_module("shield_config_test", "scripts/release_shield/config.py")
    sync_mod = _load_script_module(
        "sync_public_repo_test", "scripts/release_shield/sync_public_repo.py"
    )

    fake_private = tmp_path / "private_repo"
    fake_private.mkdir()
    marker = fake_private / "README.md"
    marker.write_text("DO NOT TOUCH PRIVATE REPO\n", encoding="utf-8")

    cfg = cfg_mod.ShieldConfig(
        repo_root=fake_private,
        config_path=fake_private / "shield.yaml",
        default_profile="balanced",
        release_base_url="https://example.invalid/releases",
        work_root=tmp_path / "work",
        public_repo_dir=fake_private,  # Misconfigured: points to private repo!
        build_venv_dir=tmp_path / "venv",
        node_tools_dir=tmp_path / "node",
        release_private_key=tmp_path / "key.pem",
        telemetry_relay_config=tmp_path / "relay.json",
        jlc_whitelist=[],
        python_private_packages=[],
        tool_paths={},
        profiles={"balanced": {}},
    )

    res = sync_mod.sync_public_repo(cfg, version="0.1.0", commit=False)
    assert res.ok is False
    assert any("source repository" in err for err in res.errors)
    assert marker.read_text(encoding="utf-8") == "DO NOT TOUCH PRIVATE REPO\n"

    # Non-standalone .git pointer file must be rejected by _ensure_standalone_git_repo.
    ptr_dir = tmp_path / "pointer_repo"
    ptr_dir.mkdir()
    (ptr_dir / ".git").write_text("gitdir: ../private_repo/.git\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="non-standalone"):
        sync_mod._ensure_standalone_git_repo(ptr_dir, cfg)


def test_sync_public_repo_sha256_format_mismatch_and_non_ascii_history_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_mod = _load_script_module("shield_config_test", "scripts/release_shield/config.py")
    sync_mod = _load_script_module(
        "sync_public_repo_test", "scripts/release_shield/sync_public_repo.py"
    )

    # 1. Existing sha1 repo must fail closed when config requires sha256.
    sha1_dir = tmp_path / "pub_sha1"
    _init_temp_git_repo(sha1_dir, object_format="sha1")
    cfg = cfg_mod.ShieldConfig(
        repo_root=tmp_path / "priv",
        config_path=tmp_path / "shield.yaml",
        default_profile="balanced",
        release_base_url="https://example.invalid/releases",
        work_root=tmp_path / "work",
        public_repo_dir=sha1_dir,
        build_venv_dir=tmp_path / "venv",
        node_tools_dir=tmp_path / "node",
        release_private_key=tmp_path / "key.pem",
        telemetry_relay_config=tmp_path / "relay.json",
        jlc_whitelist=[],
        python_private_packages=[],
        tool_paths={},
        profiles={"balanced": {}},
        public_git_object_format="sha256",
    )
    with pytest.raises(RuntimeError, match="object-format mismatch"):
        sync_mod._ensure_standalone_git_repo(sha1_dir, cfg)

    # 2. Non-ASCII forbidden file in git history must be caught even with core.quotepath=true.
    pub_sha256 = tmp_path / "pub_sha256"
    _init_temp_git_repo(pub_sha256, object_format="sha256", quotepath=True)
    leaked = pub_sha256 / "中文板子.eprj3"
    leaked.write_text("leaked\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=pub_sha256, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "feat(release): publish v0.1.0"],
        cwd=pub_sha256,
        check=True,
        capture_output=True,
    )
    # Remove from working tree so ONLY git history contains the non-ASCII forbidden file.
    leaked.unlink()
    subprocess.run(["git", "add", "-A"], cwd=pub_sha256, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "chore(cleanup): remove file"],
        cwd=pub_sha256,
        check=True,
        capture_output=True,
    )

    audit = sync_mod.audit_public_repo(pub_sha256, require_git=True)
    assert audit["ok"] is False
    codes = {v["code"] for v in audit["violations"]}
    paths = {v["path"] for v in audit["violations"]}
    assert "FORBIDDEN_GIT_HISTORY_PATH" in codes
    assert "中文板子.eprj3" in paths

    # 3. Non-zero git log exit code must fail closed (never silently pass).
    orig_run_git = sync_mod._run_git

    def _fail_log(cwd: Path, args: list[str], *, check: bool = True, timeout: float = 60.0) -> Any:
        if "log" in args:
            return subprocess.CompletedProcess(
                ["git", *args], 128, stdout="", stderr="corrupt pack"
            )
        return orig_run_git(cwd, args, check=check, timeout=timeout)

    monkeypatch.setattr(sync_mod, "_run_git", _fail_log)
    failed_audit = sync_mod.audit_public_repo(pub_sha256, require_git=True)
    assert failed_audit["ok"] is False
    assert any(v["code"] == "GIT_HISTORY_AUDIT_FAILED" for v in failed_audit["violations"])


def test_shield_config_find_cl_exe_uses_utf8_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_mod = _load_script_module("shield_config_test", "scripts/release_shield/config.py")
    cfg = cfg_mod.ShieldConfig(
        repo_root=tmp_path,
        config_path=tmp_path / "shield.yaml",
        default_profile="balanced",
        release_base_url="https://example.invalid",
        work_root=tmp_path / "work",
        public_repo_dir=tmp_path / "pub",
        build_venv_dir=tmp_path / "venv",
        node_tools_dir=tmp_path / "node",
        release_private_key=tmp_path / "key.pem",
        telemetry_relay_config=tmp_path / "relay.json",
        jlc_whitelist=[],
        python_private_packages=[],
        tool_paths={},
        profiles={"balanced": {}},
    )
    monkeypatch.setattr(cfg_mod, "_which_first", lambda *_names: None)
    seen: list[dict[str, Any]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs)
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    monkeypatch.setattr(cfg_mod.subprocess, "run", _fake_run)
    cfg_mod._find_cl_exe(cfg, "vswhere.exe")
    assert seen
    for kw in seen:
        assert kw.get("encoding") == "utf-8"
        assert kw.get("errors") == "replace"
        assert kw.get("stdin") == subprocess.DEVNULL


# ---------------------------------------------------------------------------
# 4. scripts/ota_publish.py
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

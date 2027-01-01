"""Benchmark cold-load hash counts and warm-hit read_project() latency."""

from __future__ import annotations

import json
import shutil
import tempfile
import zipfile
from pathlib import Path
from statistics import median
from time import perf_counter

from eprjphys.core.vault_crypto import seal_bytes, vault_key_scope
from eprjphys.orchestration import project_cache
from eprjphys.vcs import archive as vcs_archive

TARGET_BYTES = int(8.01 * 1024 * 1024)
FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "public"


def _build_large_epro2(dst: Path) -> Path:
    base = FIXTURES / "mini_2layer.epro2"
    with zipfile.ZipFile(base, "r") as src, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_STORED) as out:
        for info in src.infolist():
            out.writestr(info, src.read(info.filename))
        current = dst.stat().st_size if dst.exists() else 0
        pad = max(0, TARGET_BYTES - current - 256)
        out.writestr("PAD/filler.bin", b"0" * pad)
    return dst


def _build_large_eprj3(dst: Path, num_files: int = 18) -> Path:
    shutil.copytree(FIXTURES / "mini_4layer.eprj3", dst)
    existing = [
        f
        for f in dst.rglob("*")
        if f.is_file()
        and (f.suffix.lower() in project_cache._PROJECT_FILES or f.name.lower() == "project.json")
    ]
    extra_needed = max(0, num_files - len(existing))
    extra_dir = dst / "FOOTPRINT"
    extra_dir.mkdir(parents=True, exist_ok=True)
    current_bytes = sum(f.stat().st_size for f in existing)
    per_file = max(1024, (TARGET_BYTES - current_bytes) // max(1, extra_needed))
    for i in range(extra_needed):
        (extra_dir / f"extra_{i:02d}.efoo2").write_bytes(b" " * per_file)
    return dst


def _measure(label: str, path: Path, *, iterations: int = 50, vault_key: bytes | None = None) -> dict:
    project_cache.clear_projects()
    real_hash = vcs_archive.compute_file_sha256
    calls: list[Path] = []

    def counting_hash(p, *, vault_key=None):
        calls.append(Path(p))
        return real_hash(p, vault_key=vault_key)

    vcs_archive.compute_file_sha256 = counting_hash
    try:
        ctx = vault_key_scope(vault_key) if vault_key is not None else None
        if ctx is not None:
            ctx.__enter__()
        try:
            t0 = perf_counter()
            proj = project_cache.read_project(path)
            proj.require_single()
            _ = proj.board
            cold_ms = (perf_counter() - t0) * 1000.0
            cold_hashes = len(calls)

            calls.clear()
            warm_samples: list[float] = []
            for _ in range(iterations):
                t1 = perf_counter()
                warm = project_cache.read_project(path)
                warm_samples.append((perf_counter() - t1) * 1000.0)
                assert warm is proj
            warm_hashes = len(calls)
        finally:
            if ctx is not None:
                ctx.__exit__(None, None, None)
    finally:
        vcs_archive.compute_file_sha256 = real_hash

    return {
        "case": label,
        "cold_ms": round(cold_ms, 3),
        "cold_hash_calls": cold_hashes,
        "warm_median_ms": round(median(warm_samples), 4),
        "warm_max_ms": round(max(warm_samples), 4),
        "warm_hash_calls": warm_hashes,
    }


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="eprjphys_stamp_bench_") as tmp:
        root = Path(tmp)
        plain_epro2 = _build_large_epro2(root / "large.epro2")
        key = bytes(range(32))
        sealed_epro2 = root / "large_sealed.epro2"
        sealed_epro2.write_bytes(
            seal_bytes(key, plain_epro2.read_bytes(), aad=sealed_epro2.name.encode(), context=b"managed-board")
        )
        eprj3_dir = _build_large_eprj3(root / "large.eprj3", num_files=18)

        results = [
            _measure("plain_8MiB_epro2", plain_epro2),
            _measure("epv1_8MiB_epro2", sealed_epro2, vault_key=key),
            _measure("dir_18file_8MiB_eprj3", eprj3_dir),
        ]
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

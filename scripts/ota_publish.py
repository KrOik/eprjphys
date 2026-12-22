"""Sign (Ed25519 + CNCF TUF) and publish EprjPhys static OTA knowledge packs.

Uses upstream CNCF ``python-tuf`` (run via ``uv run --with tuf --with cryptography``)
to generate standard TUF v1 metadata (``root.json``, ``targets.json``,
``snapshot.json``, ``timestamp.json``) alongside EprjPhys's Ed25519-signed
``manifest.json`` and content-addressed ``packs/<sha256>.json``.

Supported static hosting targets (zero custom server required):
- **Netlify / Cloudflare Pages / GitHub Pages** (directory tree with ``_headers``
  for ``Cache-Control``, ``ETag``/``304``, and ``X-Content-Type-Options: nosniff``;
  compatible with ``netlify.toml`` + ``docs/guide/public/ota/v1/``).
- **GitHub Releases** (``--github-release <tag>`` via ``gh release upload --clobber``
  with flat asset URLs).

Security hygiene:
- Never stores private keys, tokens, or private server details in git-tracked files.
- All signing keys live under gitignored ``.local/`` paths or env overrides.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from eprjphys import __version__  # noqa: E402
from eprjphys.core.ota_registry import OTA_SCHEMA_VERSION, validate_ota_pack  # noqa: E402
from eprjphys.server.ota_catalogs import (  # noqa: E402
    OtaRemoteSyncClient,
    OtaRemoteSyncConfig,
    canonical_pack_bytes,
    sign_ota_pack,
    verify_ota_pack_signature,
)
from eprjphys.server.release_trust import (  # noqa: E402
    DEFAULT_PRIVATE_KEY_RELPATH,
    OFFICIAL_RELEASE_KEY_ID,
    OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64,
    RELEASE_PRIVATE_KEY_ENV,
    decode_private_key_pem,
)

TUF_ROLES: tuple[str, ...] = ("root", "targets", "snapshot", "timestamp")

STATIC_HEADERS_CONTENT: str = """\
/manifest.json
  Cache-Control: no-cache
  X-Content-Type-Options: nosniff

/tuf/*
  Cache-Control: no-cache
  X-Content-Type-Options: nosniff

/packs/*
  Cache-Control: public, max-age=31536000, immutable
  X-Content-Type-Options: nosniff

/bundles/*
  Cache-Control: public, max-age=31536000, immutable
  X-Content-Type-Options: nosniff
"""


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _utc_iso(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_baseline_pack(pack_id: str, revision: str, notes: str) -> dict[str, Any]:
    return {
        "schema_version": OTA_SCHEMA_VERSION,
        "pack_id": pack_id,
        "revision": revision,
        "published_at": _utc_iso(),
        "min_engine_version": __version__,
        "notes": notes,
        "domains": {},
    }


def _load_or_create_tuf_signers(keys_dir: Path) -> dict[str, Any]:
    """Load or generate Ed25519 TUF role signers stored strictly under ``keys_dir``."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from securesystemslib.signer import CryptoSigner, SSlibKey

    keys_dir.mkdir(parents=True, exist_ok=True)
    signers: dict[str, Any] = {}
    for role in TUF_ROLES:
        pem_path = keys_dir / f"tuf_{role}_ed25519.pem"
        if pem_path.is_file():
            priv_key = serialization.load_pem_private_key(
                pem_path.read_bytes(), password=None
            )
            if not isinstance(priv_key, Ed25519PrivateKey):
                raise ValueError(f"Expected Ed25519 key in {pem_path}")
        else:
            priv_key = Ed25519PrivateKey.generate()
            pem_bytes = priv_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
            pem_path.write_bytes(pem_bytes)
            if os.name != "nt":
                os.chmod(pem_path, 0o600)

        pub_key = SSlibKey.from_crypto(priv_key.public_key())
        signers[role] = CryptoSigner(priv_key, pub_key)
    return signers


def _load_repo_state(keys_dir: Path) -> dict[str, int]:
    state_path = keys_dir / "tuf_repo_state.json"
    if state_path.is_file():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {role: max(1, int(data.get(role, 0))) for role in TUF_ROLES}
        except (OSError, ValueError, TypeError):
            pass
    return {"root": 1, "targets": 0, "snapshot": 0, "timestamp": 0}


def _save_repo_state(keys_dir: Path, state: dict[str, int]) -> None:
    state_path = keys_dir / "tuf_repo_state.json"
    state_path.write_text(
        json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _generate_tuf_metadata(
    *,
    keys_dir: Path,
    tuf_dir: Path,
    target_files: dict[str, bytes],
    flat_urls: bool = False,
) -> dict[str, Any]:
    """Generate signed CNCF TUF v1 metadata (root, targets, snapshot, timestamp)."""
    from tuf.api.metadata import (
        Metadata,
        MetaFile,
        Root,
        Snapshot,
        TargetFile,
        Targets,
        Timestamp,
    )

    signers = _load_or_create_tuf_signers(keys_dir)
    state = _load_repo_state(keys_dir)
    root_ver = max(1, state.get("root", 1))
    targets_ver = state.get("targets", 0) + 1
    snapshot_ver = state.get("snapshot", 0) + 1
    timestamp_ver = state.get("timestamp", 0) + 1

    now = _utc_now()
    root_obj = Root(
        version=root_ver,
        spec_version="1.0.31",
        expires=now + timedelta(days=365),
        consistent_snapshot=False,
    )
    for role in TUF_ROLES:
        root_obj.add_key(signers[role].public_key, role)
    root_md = Metadata(root_obj)
    root_md.sign(signers["root"])

    targets_map: dict[str, TargetFile] = {}
    for rel_path, raw in sorted(target_files.items()):
        targets_map[rel_path] = TargetFile(
            length=len(raw),
            hashes={"sha256": hashlib.sha256(raw).hexdigest()},
            path=rel_path,
        )
    targets_md = Metadata(
        Targets(
            version=targets_ver,
            spec_version="1.0.31",
            expires=now + timedelta(days=90),
            targets=targets_map,
        )
    )
    targets_md.sign(signers["targets"])

    snapshot_md = Metadata(
        Snapshot(
            version=snapshot_ver,
            spec_version="1.0.31",
            expires=now + timedelta(days=30),
            meta={"targets.json": MetaFile(version=targets_ver)},
        )
    )
    snapshot_md.sign(signers["snapshot"])

    timestamp_md = Metadata(
        Timestamp(
            version=timestamp_ver,
            spec_version="1.0.31",
            expires=now + timedelta(days=7),
            snapshot_meta=MetaFile(version=snapshot_ver),
        )
    )
    timestamp_md.sign(signers["timestamp"])

    tuf_dir.mkdir(parents=True, exist_ok=True)
    root_md.to_file(str(tuf_dir / "root.json"))
    root_md.to_file(str(tuf_dir / f"{root_ver}.root.json"))
    targets_md.to_file(str(tuf_dir / "targets.json"))
    snapshot_md.to_file(str(tuf_dir / "snapshot.json"))
    timestamp_md.to_file(str(tuf_dir / "timestamp.json"))

    _save_repo_state(
        keys_dir,
        {
            "root": root_ver,
            "targets": targets_ver,
            "snapshot": snapshot_ver,
            "timestamp": timestamp_ver,
        },
    )
    prefix = "" if flat_urls else "tuf/"
    return {
        "spec_version": "1.0.31",
        "metadata_url": prefix or "./",
        "root": f"{prefix}root.json",
        "timestamp": f"{prefix}timestamp.json",
        "snapshot": f"{prefix}snapshot.json",
        "targets": f"{prefix}targets.json",
        "root_version": root_ver,
        "targets_version": targets_ver,
        "snapshot_version": snapshot_ver,
        "timestamp_version": timestamp_ver,
    }


def stage_ota_release(
    *,
    pack: dict[str, Any],
    private_key_path: Path,
    tuf_keys_dir: Path,
    out_dir: Path,
    flat_urls: bool = False,
    write_headers: bool = True,
) -> dict[str, Any]:
    """Validate, sign (Ed25519 + TUF), and stage a static OTA tree under ``out_dir``."""
    normalized = validate_ota_pack(pack)
    pack_bytes = canonical_pack_bytes(normalized)
    pack_sha256 = hashlib.sha256(pack_bytes).hexdigest()

    seed = decode_private_key_pem(private_key_path.read_text(encoding="utf-8"))
    signature_b64 = sign_ota_pack(normalized, seed)
    if not verify_ota_pack_signature(
        normalized,
        signature_b64,
        public_key_raw_b64=OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64,
    ):
        raise RuntimeError(
            "Self-verification failed: signing key does not match "
            "OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    if flat_urls:
        pack_rel = f"{pack_sha256}.json"
        (out_dir / pack_rel).write_bytes(pack_bytes)
        tuf_dir = out_dir
    else:
        packs_dir = out_dir / "packs"
        tuf_dir = out_dir / "tuf"
        packs_dir.mkdir(parents=True, exist_ok=True)
        tuf_dir.mkdir(parents=True, exist_ok=True)
        pack_rel = f"packs/{pack_sha256}.json"
        (out_dir / pack_rel).write_bytes(pack_bytes)

    manifest_base: dict[str, Any] = {
        "schema_version": normalized["schema_version"],
        "pack_id": normalized["pack_id"],
        "revision": normalized["revision"],
        "published_at": normalized["published_at"],
        "pack_url": pack_rel,
        "sha256": pack_sha256,
        "bytes": len(pack_bytes),
        "signature": signature_b64,
        "key_id": OFFICIAL_RELEASE_KEY_ID,
    }

    tuf_info = _generate_tuf_metadata(
        keys_dir=tuf_keys_dir,
        tuf_dir=tuf_dir,
        target_files={pack_rel: pack_bytes},
        flat_urls=flat_urls,
    )
    manifest = {**manifest_base, "tuf": tuf_info}
    manifest_bytes = (
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    (out_dir / "manifest.json").write_bytes(manifest_bytes)

    if write_headers and not flat_urls:
        (out_dir / "_headers").write_text(STATIC_HEADERS_CONTENT, encoding="utf-8")

    return {
        "pack_id": normalized["pack_id"],
        "revision": normalized["revision"],
        "sha256": pack_sha256,
        "bytes": len(pack_bytes),
        "key_id": OFFICIAL_RELEASE_KEY_ID,
        "out_dir": str(out_dir),
        "flat_urls": flat_urls,
        "tuf": tuf_info,
    }


def upload_to_github_release(
    *,
    out_dir: Path,
    tag: str,
    repo: str = "",
) -> list[str]:
    """Upload staged OTA files to a GitHub Release via ``gh release upload --clobber``."""
    gh_bin = shutil.which("gh")
    if not gh_bin:
        raise RuntimeError(
            "GitHub CLI (`gh`) not found on PATH. Install `gh` and run `gh auth login`, "
            "or deploy the staged directory to Netlify / GitHub Pages."
        )
    files = sorted(
        str(p)
        for p in out_dir.rglob("*.json")
        if p.is_file()
    )
    if not files:
        raise RuntimeError(f"No JSON artifacts found under {out_dir}")

    cmd = [gh_bin, "release", "upload", "--clobber"]
    if repo:
        cmd.extend(["--repo", repo])
    cmd.extend(["--", tag, *files])
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"GitHub CLI executable not found: {gh_bin}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"`gh release upload` timed out after {exc.timeout}s") from exc
    except OSError as exc:
        raise RuntimeError(f"`gh release upload` failed to start: {exc}") from exc
    if proc.returncode != 0:
        raise RuntimeError(
            f"`gh release upload` failed (exit {proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return [Path(f).name for f in files]


def verify_live_manifest(manifest_url: str) -> dict[str, Any]:
    """Run live ETag/304 conditional check and OtaRemoteSyncClient dry_run verification."""
    req1 = urllib.request.Request(
        manifest_url,
        method="GET",
        headers={"User-Agent": "EprjPhys-OTA-Publisher/1"},
    )
    with urllib.request.urlopen(req1, timeout=15) as resp1:
        status1 = resp1.status
        etag = resp1.headers.get("ETag")
        cache_control = resp1.headers.get("Cache-Control")

    status_304: int | None = None
    if etag:
        req2 = urllib.request.Request(
            manifest_url,
            method="GET",
            headers={
                "If-None-Match": etag,
                "User-Agent": "EprjPhys-OTA-Publisher/1",
            },
        )
        try:
            with urllib.request.urlopen(req2, timeout=15) as resp2:
                status_304 = resp2.status
        except urllib.error.HTTPError as exc:
            status_304 = exc.code

    client = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url=manifest_url,
            require_https=True,
            require_signature=True,
        )
    )
    sync_result = client.sync(dry_run=True)
    return {
        "http_status": status1,
        "etag": etag,
        "cache_control": cache_control,
        "conditional_if_none_match_status": status_304,
        "remote_sync_dry_run": sync_result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Sign (Ed25519 + CNCF TUF) and stage/publish EprjPhys static OTA packs "
            "(Netlify / GitHub Pages / GitHub Releases)."
        )
    )
    parser.add_argument("--pack", type=Path, default=None, help="Path to OTA pack JSON")
    parser.add_argument(
        "--baseline",
        action="store_true",
        help="Generate a baseline schema_version=1 OTA knowledge pack if --pack is omitted",
    )
    parser.add_argument("--pack-id", default="eprjphys-official-catalog")
    parser.add_argument(
        "--revision",
        default=_utc_now().strftime("%Y.%m.%d.%H%M"),
    )
    parser.add_argument(
        "--notes",
        default="EprjPhys official signed OTA knowledge pack (Ed25519 + CNCF TUF).",
    )
    parser.add_argument(
        "--private-key",
        type=Path,
        default=Path(
            os.environ.get(RELEASE_PRIVATE_KEY_ENV)
            or (REPO_ROOT / DEFAULT_PRIVATE_KEY_RELPATH)
        ),
    )
    parser.add_argument(
        "--tuf-keys-dir",
        type=Path,
        default=Path(
            os.environ.get("EPRJPHYS_OTA_TUF_KEYS_DIR")
            or (REPO_ROOT / ".local" / "ota-keys")
        ),
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / ".local" / "ota-stage" / "v1",
        help=(
            "Output directory for the static OTA tree "
            "(e.g. docs/guide/public/ota/v1 for Netlify/VitePress)"
        ),
    )
    parser.add_argument(
        "--flat-urls",
        action="store_true",
        help="Emit flat filenames (required for GitHub Releases asset URLs)",
    )
    parser.add_argument(
        "--no-headers",
        action="store_true",
        help="Skip writing static _headers file into --out-dir",
    )
    parser.add_argument(
        "--github-release",
        default="",
        help="Optional GitHub Release tag to upload staged JSON assets via `gh release upload`",
    )
    parser.add_argument(
        "--github-repo",
        default=os.environ.get("EPRJPHYS_OTA_GITHUB_REPO", ""),
        help="Optional owner/repo for --github-release",
    )
    parser.add_argument(
        "--verify-url",
        default=os.environ.get("EPRJPHYS_OTA_VERIFY_URL", ""),
        help="Optional live HTTPS manifest URL to verify ETag/304 + Ed25519 sync",
    )
    args = parser.parse_args(argv)

    if args.pack is not None:
        pack = json.loads(args.pack.read_text(encoding="utf-8"))
    elif args.baseline:
        pack = _build_baseline_pack(args.pack_id, args.revision, args.notes)
    else:
        parser.error("Provide --pack <path.json> or --baseline.")

    flat = bool(args.flat_urls or args.github_release)
    staged = stage_ota_release(
        pack=pack,
        private_key_path=args.private_key,
        tuf_keys_dir=args.tuf_keys_dir,
        out_dir=args.out_dir,
        flat_urls=flat,
        write_headers=not args.no_headers,
    )
    result: dict[str, Any] = {"ok": True, "staged": staged}

    if args.github_release:
        uploaded = upload_to_github_release(
            out_dir=args.out_dir,
            tag=args.github_release,
            repo=args.github_repo,
        )
        result["github_release"] = {
            "tag": args.github_release,
            "uploaded_assets": uploaded,
        }

    if args.verify_url:
        result["live_verification"] = verify_live_manifest(args.verify_url)

    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""CLI domain handlers for `watermark` and `telemetry`."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eprjphys.cli.common import add_pretty_arg

Resolver = Callable[[str], Any]

_WATERMARK_MODES: tuple[str, ...] = (
    "auto",
    "screen_tile",
    "dwt_dct_svd",
    "unicode_zw",
    "struct_seal",
    "dist_archive",
    "html",
    "xml",
    "csv",
    "zip",
)


def register_watermark(wm_sub: Any, *, resolve: Resolver) -> None:
    surface_codes = resolve("SURFACE_CODES")

    hm_weave_p = wm_sub.add_parser(
        "embed",
        help="Embed an implicit EPWM v1 watermark into an image, report, text, or archive.",
    )
    hm_weave_p.add_argument(
        "src",
        nargs="?",
        type=Path,
        default=None,
        help="Input file path (PNG, HTML, MD, CSV, JSON, SARIF, XML, .eext, .zip, text).",
    )
    hm_weave_p.add_argument(
        "-o",
        "--out",
        "--output",
        dest="out",
        type=Path,
        default=None,
        help="Destination file path (defaults to in-place update of <src>).",
    )
    hm_weave_p.add_argument(
        "--text",
        type=str,
        default=None,
        help="Inline text to watermark instead of a file.",
    )
    hm_weave_p.add_argument(
        "--surface",
        choices=tuple(sorted(surface_codes.keys())),
        default="cli",
        help="Watermark origin surface tag (default: cli).",
    )
    hm_weave_p.add_argument(
        "--mode",
        choices=_WATERMARK_MODES,
        default="auto",
        help="Watermark carrier mode (default: auto).",
    )
    hm_weave_p.add_argument(
        "--channel",
        type=str,
        default="",
        help="Optional distribution/build channel tag folded into build_fp.",
    )
    hm_weave_p.add_argument(
        "--install-fp",
        type=str,
        default=None,
        help="Optional explicit 8-hex installation fingerprint or seed.",
    )
    hm_weave_p.add_argument(
        "--key",
        type=str,
        default=None,
        help="Optional explicit HMAC signing key (overrides EPRJPHYS_WATERMARK_KEY).",
    )
    add_pretty_arg(hm_weave_p)

    hm_extract_p = wm_sub.add_parser(
        "extract",
        help="Blindly detect, decode, and verify an EPWM v1 implicit watermark.",
    )
    hm_extract_p.add_argument(
        "target",
        nargs="?",
        type=str,
        default=None,
        help="Target file path (screenshot/PNG, HTML/MD/CSV/JSON/XML, .eext/.zip) or epwm1 seal.",
    )
    hm_extract_p.add_argument(
        "--text",
        type=str,
        default=None,
        help="Inline copied text or seal token to inspect instead of a file.",
    )
    hm_extract_p.add_argument(
        "--key",
        type=str,
        default=None,
        help="Optional explicit HMAC verification key (overrides EPRJPHYS_WATERMARK_KEY).",
    )
    hm_extract_p.add_argument(
        "--allow-invalid-mac",
        action="store_true",
        help="Return decoded payload even if the HMAC tag fails verification.",
    )
    hm_extract_p.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 if no verified watermark is extracted.",
    )
    add_pretty_arg(hm_extract_p)

    wm_cfg_p = wm_sub.add_parser(
        "config",
        help="Inspect or update automatic export watermarking opt-in settings.",
    )
    wm_toggle = wm_cfg_p.add_mutually_exclusive_group()
    wm_toggle.add_argument(
        "--enable",
        dest="enabled",
        action="store_true",
        default=None,
        help="Enable automatic EPWM v1 watermarking on exported reports and artifacts.",
    )
    wm_toggle.add_argument(
        "--disable",
        dest="enabled",
        action="store_false",
        help="Disable automatic EPWM v1 watermarking on exported reports and artifacts.",
    )
    wm_clip_toggle = wm_cfg_p.add_mutually_exclusive_group()
    wm_clip_toggle.add_argument(
        "--clipboard-enable",
        dest="clipboard_enabled",
        action="store_true",
        default=None,
        help="Enable clipboard copy-guard watermarking (independent of report watermarking).",
    )
    wm_clip_toggle.add_argument(
        "--clipboard-disable",
        dest="clipboard_enabled",
        action="store_false",
        help="Disable clipboard copy-guard watermarking.",
    )
    wm_cfg_p.add_argument("--build", type=str, default=None, help="Build metadata field (max 64 chars).")
    wm_cfg_p.add_argument("--channel", type=str, default=None, help="Distribution channel field (max 48 chars).")
    wm_cfg_p.add_argument("--author", type=str, default=None, help="Author metadata field (max 64 chars).")
    wm_cfg_p.add_argument("--project", type=str, default=None, help="Project metadata field (max 64 chars).")
    wm_cfg_p.add_argument("--custom", type=str, default=None, help="Custom metadata field (max 128 chars).")
    add_pretty_arg(wm_cfg_p)


def register_telemetry(tel_sub: Any, *, resolve: Resolver) -> None:
    valid_providers = resolve("VALID_PROVIDERS")

    tel_summary_p = tel_sub.add_parser(
        "summary",
        help="Inspect local zero-PII telemetry rollup and spool status.",
    )
    add_pretty_arg(tel_summary_p)

    tel_privacy_p = tel_sub.add_parser(
        "privacy",
        help="Inspect or update telemetry consent and remote exporter configuration.",
    )
    tel_toggle = tel_privacy_p.add_mutually_exclusive_group()
    tel_toggle.add_argument(
        "--enable",
        dest="enabled",
        action="store_true",
        default=None,
        help="Enable anonymous zero-PII telemetry.",
    )
    tel_toggle.add_argument(
        "--disable",
        dest="enabled",
        action="store_false",
        help="Disable telemetry collection and remote export.",
    )
    tel_privacy_p.add_argument(
        "--provider",
        choices=tuple(sorted(valid_providers)),
        default=None,
        help="Remote telemetry exporter protocol (none|posthog|otlp|umami|webhook).",
    )
    tel_privacy_p.add_argument(
        "--endpoint",
        type=str,
        default=None,
        help="Remote telemetry HTTP(S) endpoint URL (pass empty string to clear).",
    )
    tel_privacy_p.add_argument(
        "--api-key",
        type=str,
        default=None,
        help="Remote exporter API key / token / webhook secret.",
    )
    tel_privacy_p.add_argument(
        "--flush-interval",
        type=float,
        default=None,
        help="Background flush interval in seconds (0.1 to 86400).",
    )
    tel_privacy_p.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Maximum events per remote flush batch (1 to 200).",
    )
    add_pretty_arg(tel_privacy_p)

    tel_flush_p = tel_sub.add_parser(
        "flush",
        help="Flush queued telemetry events to the configured remote backend.",
    )
    tel_flush_p.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="Per-request HTTP timeout in seconds (default: 3.0).",
    )
    tel_flush_p.add_argument(
        "--max-batches",
        type=int,
        default=10,
        help="Maximum queued batches to flush (default: 10).",
    )
    tel_flush_p.add_argument(
        "--force",
        action="store_true",
        help="Bypass active backoff timer and attempt flush immediately.",
    )
    add_pretty_arg(tel_flush_p)

    tel_dossier_p = tel_sub.add_parser(
        "export",
        help="Export an offline zero-PII telemetry analytics dossier.",
    )
    tel_dossier_p.add_argument(
        "-o",
        "--out",
        "--output",
        dest="out",
        type=Path,
        default=None,
        help="Optional output JSON file path (prints full dossier to stdout when omitted).",
    )
    tel_dossier_p.add_argument(
        "--recent",
        type=int,
        default=200,
        help="Maximum recent sanitized events to include (default: 200).",
    )
    add_pretty_arg(tel_dossier_p)

    tel_purge_p = tel_sub.add_parser(
        "purge",
        help="Delete local telemetry spool files/stats and optionally request remote erasure.",
    )
    tel_purge_p.add_argument(
        "--remote",
        action="store_true",
        help="Also send an HMAC-signed DELETE /erase request to the configured telemetry relay.",
    )
    tel_purge_p.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="HTTP timeout in seconds for remote erasure (default: 5.0).",
    )
    add_pretty_arg(tel_purge_p)


def cmd_watermark(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    action = str(args.cli_action)
    dumps_canonical = resolve("dumps_canonical")
    exit_fn = resolve("result_exit_code")
    vcs_svc = resolve("vcs_service")
    if action == "embed":
        result = vcs_svc.run_watermark_embed(
            src_path=args.src,
            dst_path=args.out,
            text=args.text,
            surface=str(args.surface),
            mode=str(args.mode),
            channel=str(args.channel or ""),
            install_fp=args.install_fp,
            key=args.key,
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if action == "extract":
        if args.text is not None and args.target is not None:
            raise ValueError("Provide either <target> or --text, not both.")
        path: Path | None = None
        text: str | None = None
        if args.text is not None:
            text = str(args.text)
        elif args.target is not None:
            raw_target = str(args.target)
            cand = Path(raw_target)
            if cand.is_file():
                path = cand
            elif raw_target.strip().startswith(resolve("EPWM_SEAL_PREFIX")):
                text = raw_target
            else:
                raise FileNotFoundError(f"Watermark target file not found: {raw_target}")
        else:
            raise ValueError("Provide a file <target> or --text <text> to extract a watermark.")
        result = vcs_svc.run_watermark_extract(
            path=path,
            text=text,
            require_valid_mac=not bool(args.allow_invalid_mac),
            key=args.key,
        )
        print(dumps_canonical(result, pretty=pretty))
        if bool(args.strict) and not bool(result.get("verified")):
            return exit_fn(result, failure="Watermark verification failed.")
        return exit_fn(result)
    if action == "config":
        tracker = resolve("get_telemetry_tracker")()
        field_updates = {
            key: getattr(args, key)
            for key in ("build", "channel", "author", "project", "custom")
            if getattr(args, key, None) is not None
        }
        has_updates = (
            args.enabled is not None
            or args.clipboard_enabled is not None
            or bool(field_updates)
        )
        wm_state = (
            tracker.set_watermark(
                enabled=args.enabled,
                clipboard_enabled=args.clipboard_enabled,
                fields=field_updates or None,
            )
            if has_updates
            else tracker.get_watermark_state()
        )
        result = {"ok": True, "watermark": wm_state}
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    return 1


def cmd_telemetry(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    action = str(args.cli_action)
    dumps_canonical = resolve("dumps_canonical")
    exit_fn = resolve("result_exit_code")
    kit_svc = resolve("kit_service")
    if action == "summary":
        result = kit_svc.run_telemetry_summary()
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if action == "privacy":
        result = kit_svc.run_telemetry_privacy(
            enabled=args.enabled,
            provider=args.provider,
            endpoint=args.endpoint,
            api_key=args.api_key,
            flush_interval_s=args.flush_interval,
            batch_size=args.batch_size,
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if action == "flush":
        result = resolve("get_telemetry_tracker")().flush(
            timeout_s=float(args.timeout),
            max_batches=int(args.max_batches),
            force=bool(args.force),
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if action == "export":
        dossier = resolve("get_telemetry_tracker")().export_dossier(
            out_path=args.out,
            include_recent_events=int(args.recent),
        )
        if args.out is not None:
            out_payload: dict[str, Any] = {
                "ok": True,
                "output_path": str(args.out),
                "exported_at": dossier["exported_at"],
                "total_events": dossier["summary"]["stats"]["total_events"],
                "recent_events_count": len(dossier["recent_events"]),
                "summary": dossier["summary"],
            }
        else:
            out_payload = {"ok": True, **dossier}
        print(dumps_canonical(out_payload, pretty=pretty))
        return exit_fn(out_payload)
    if action == "purge":
        result = resolve("get_telemetry_tracker")().purge(
            remote=bool(args.remote),
            timeout_s=float(args.timeout),
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    return 1

"""Fetch and process authentic canonical SVG silkscreen marks from Wikimedia Commons.

Downloads official regulatory, environmental, ISO 7010, IEC 60417, and open-source
hardware vector marks, preserves their exact official SVG geometry (never hand-redrawn),
and normalizes them into clean, monochrome, alpha-masked silkscreen-ready SVGs with
provenance metadata and official specification links.

Usage:
    uv run python scripts/fetch_silkscreen_svgs.py [--force]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

USER_AGENT = "EprjPhysSilkscreenFetcher/0.1 (local-dev)"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_ROOT = REPO_ROOT / "jlc-extension" / "assets" / "silkscreen_sources"
RAW_DIR = OUT_ROOT / "raw"
PROCESSED_DIR = OUT_ROOT / "processed"
MANIFEST_PATH = OUT_ROOT / "manifest.json"

# Matches check_ui_spec.py HEX_RE so processed SVGs are guaranteed 0 RAW_HEX_COLOUR violations.
HEX_COLOR_RE = re.compile(
    r"(?<![&\w#])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])"
)
URL_RE = re.compile(r"https?://[^\s\"'<>)]+", re.I)
FONT_SIZE_RE = re.compile(r"font-size\s*[:=]\s*['\"]?(\d*\.?\d+)(?:px)?", re.I)
RGB_FUNC_RE = re.compile(
    r"rgba?\(\s*([\d.]+%?)\s*[,\s]\s*([\d.]+%?)\s*[,\s]\s*([\d.]+%?)(?:\s*[,/]\s*([\d.]+%?))?\s*\)",
    re.I,
)
URL_REF_RE = re.compile(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)", re.I)

NAMED_COLORS: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "red": (255, 0, 0),
    "green": (0, 128, 0),
    "lime": (0, 255, 0),
    "blue": (0, 0, 255),
    "yellow": (255, 255, 0),
    "gold": (255, 215, 0),
    "orange": (255, 165, 0),
    "cyan": (0, 255, 255),
    "magenta": (255, 0, 255),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "darkgray": (169, 169, 169),
    "darkgrey": (169, 169, 169),
    "silver": (192, 192, 192),
    "navy": (0, 0, 128),
    "maroon": (128, 0, 0),
    "olive": (128, 128, 0),
    "teal": (0, 128, 128),
    "purple": (128, 0, 128),
    "brown": (165, 42, 42),
}

STRIP_TAGS: frozenset[str] = frozenset(
    {
        "metadata",
        "title",
        "desc",
        "script",
        "namedview",
        "perspective",
        "foreignObject",
        "grid",
        "guide",
    }
)

SHAPE_TAGS: frozenset[str] = frozenset(
    {"path", "polygon", "polyline", "circle", "ellipse", "rect", "line", "text", "use"}
)

# Apache-2.0 compatible PD/CC0 license allowlist (normalized: lowercase, single spaces).
ALLOWED_LICENSES: frozenset[str] = frozenset(
    {
        "public domain",
        "pd",
        "cc0",
        "cc0 1.0",
        "cc0 1.0 universal",
        "cc zero",
        "no restrictions",
    }
)

DISALLOWED_LICENSE_RE = re.compile(
    r"\b(?:cc\s+by\s+sa|by\s+sa|a?gpl[a-z0-9.]*|l?gpl[a-z0-9.]*|nc|non\s*commercial)\b",
    re.I,
)


def _normalize_license_hint(license_hint: str | None) -> str:
    """Normalize license hint case, punctuation separators, and whitespace."""
    return re.sub(r"[\s_-]+", " ", (license_hint or "").strip()).lower()


def validate_license_hint(license_hint: str | None, mark_id: str) -> str:
    """Validate that a Wikimedia Commons license hint is Apache-2.0 compatible (PD or CC0).

    Raises ValueError on copyleft/non-commercial markers (CC BY-SA, GPL, LGPL, NC)
    or any license outside the public-domain / CC0 allowlist.
    """
    raw = (license_hint or "").strip()
    normalized = _normalize_license_hint(raw)
    if not normalized:
        raise ValueError(f"{mark_id}: missing license_hint; only Public domain / CC0 are allowed")
    match = DISALLOWED_LICENSE_RE.search(normalized)
    if match:
        raise ValueError(
            f"{mark_id}: disallowed copyleft/non-commercial license '{raw}' "
            f"(matched '{match.group(0)}'); only Public domain / CC0 are allowed"
        )
    if normalized not in ALLOWED_LICENSES:
        raise ValueError(
            f"{mark_id}: license '{raw}' is not in the Apache-2.0 compatible "
            f"Public domain / CC0 allowlist"
        )
    return raw


@dataclass(frozen=True)
class MarkSpec:
    mark_id: str
    commons_file: str
    category: str
    source_label: str
    spec_url: str
    spec_title: str


CATALOG_SOURCES: tuple[MarkSpec, ...] = (
    # Regional / Regulatory
    MarkSpec(
        "ce",
        "Conformité_Européenne_(logo).svg",
        "regional",
        "Wikimedia Commons / EU CE Mark",
        "https://single-market-economy.ec.europa.eu/single-market/ce-marking_en",
        "EU CE Marking (Regulation (EC) No 765/2008)",
    ),
    MarkSpec(
        "ccc",
        "C.C.C.-Logo.svg",
        "regional",
        "Wikimedia Commons / CNCA CCC",
        "https://www.cnca.gov.cn/",
        "CNCA China Compulsory Certification (CCC)",
    ),
    MarkSpec(
        "ul_listed",
        "UL_Mark.svg",
        "regional",
        "Wikimedia Commons / UL Mark",
        "https://www.ul.com/marks/ul-listing-and-classification-marks",
        "UL Listing and Classification Marks",
    ),
    MarkSpec(
        "ur_recognized",
        "Recognized_Component_Mark_logo.svg",
        "regional",
        "Wikimedia Commons / UL Recognized Component",
        "https://www.ul.com/marks/ul-recognized-component-mark",
        "UL Recognized Component Mark",
    ),
    MarkSpec(
        "fcc",
        "FCC_New_Logo.svg",
        "regional",
        "Wikimedia Commons / FCC Mark",
        "https://www.fcc.gov/oet/ea/rfdevice",
        "FCC Equipment Authorization (47 CFR Part 15)",
    ),
    MarkSpec(
        "ukca",
        "UKCA_filled.svg",
        "regional",
        "Wikimedia Commons / UKCA Mark",
        "https://www.gov.uk/guidance/using-the-ukca-marking",
        "UK Government Guidance: Using the UKCA Marking",
    ),
    MarkSpec(
        "pse_diamond",
        "PSE_symbol.svg",
        "regional",
        "Wikimedia Commons / Japan PSE Diamond",
        "https://www.meti.go.jp/english/policy/economy/consumer/pse/index.html",
        "METI Electrical Appliances and Materials Safety Act (PSE Diamond)",
    ),
    MarkSpec(
        "pse_circle",
        "Otsu_PSE_image.svg",
        "regional",
        "Wikimedia Commons / Japan PSE Circle",
        "https://www.meti.go.jp/english/policy/economy/consumer/pse/index.html",
        "METI Electrical Appliances and Materials Safety Act (PSE Circle)",
    ),
    MarkSpec(
        "eac",
        "EAC-black-on-white.svg",
        "regional",
        "Wikimedia Commons / Eurasian Conformity",
        "https://www.eurasiancommission.org/",
        "Eurasian Economic Commission (EAC Technical Regulations)",
    ),
    # Environmental
    MarkSpec(
        "weee",
        "WEEE_symbol_vectors.svg",
        "environmental",
        "Wikimedia Commons / EN 50419 WEEE",
        "https://environment.ec.europa.eu/topics/waste-and-recycling/waste-electrical-and-electronic-equipment-weee_en",
        "EU WEEE Directive 2012/19/EU (EN 50419)",
    ),
    MarkSpec(
        "rohs",
        "RoHS.svg",
        "environmental",
        "Wikimedia Commons / RoHS Mark",
        "https://environment.ec.europa.eu/topics/waste-and-recycling/rohs-directive_en",
        "EU RoHS Directive 2011/65/EU",
    ),
    MarkSpec(
        "china_rohs_e",
        "EFUP_e.svg",
        "environmental",
        "Wikimedia Commons / China RoHS EFUP-e",
        "https://www.cnca.gov.cn/",
        "China RoHS SJ/T 11364 Green 'e' Mark",
    ),
    MarkSpec(
        "china_rohs_50",
        "EFUP_50.svg",
        "environmental",
        "Wikimedia Commons / China RoHS EFUP-50",
        "https://www.cnca.gov.cn/",
        "China RoHS SJ/T 11364 EFUP-50 Mark",
    ),
    MarkSpec(
        "recycling",
        "Recycling_symbol2.svg",
        "environmental",
        "Wikimedia Commons / Universal Recycling",
        "https://www.iso.org/standard/41101.html",
        "ISO 7000-1135 Universal Recycling Symbol",
    ),
    # Safety & ESD (ISO 7010 / IEC 60417 / JEDEC)
    MarkSpec(
        "esd_sensitive",
        "ESD_(Susceptible).svg",
        "safety",
        "Wikimedia Commons / IEC 60417-5134 ESD",
        "https://www.esda.org/standards/",
        "EOS/ESD Association & IEC 60417-5134 ESD Susceptibility",
    ),
    MarkSpec(
        "do_not_touch",
        "ISO_7010_P010.svg",
        "safety",
        "Wikimedia Commons / ISO 7010 P010",
        "https://www.iso.org/standard/72424.html",
        "ISO 7010:2019 P010 — Do Not Touch",
    ),
    MarkSpec(
        "high_voltage",
        "ISO_7010_W012.svg",
        "safety",
        "Wikimedia Commons / ISO 7010 W012",
        "https://www.iso.org/standard/72424.html",
        "ISO 7010:2019 W012 — Warning: Electricity",
    ),
    MarkSpec(
        "hot_surface",
        "ISO_7010_W017.svg",
        "safety",
        "Wikimedia Commons / ISO 7010 W017",
        "https://www.iso.org/standard/72424.html",
        "ISO 7010:2019 W017 — Warning: Hot Surface",
    ),
    MarkSpec(
        "laser_warning",
        "ISO_7010_W004.svg",
        "safety",
        "Wikimedia Commons / ISO 7010 W004",
        "https://www.iso.org/standard/72424.html",
        "ISO 7010:2019 W004 — Warning: Laser Beam",
    ),
    MarkSpec(
        "general_caution",
        "ISO_7010_W001.svg",
        "safety",
        "Wikimedia Commons / ISO 7010 W001",
        "https://www.iso.org/standard/72424.html",
        "ISO 7010:2019 W001 — General Warning Sign",
    ),
    MarkSpec(
        "read_manual",
        "ISO_7000_-_Ref-No_1641.svg",
        "safety",
        "Wikimedia Commons / ISO 7000-1641",
        "https://www.iso.org/obp/ui/#iso:grs:7000:1641",
        "ISO 7000-1641 — Operator's Manual / Operating Instructions",
    ),
    MarkSpec(
        "pe_ground",
        "IEC_60417_-_Ref-No_5019.svg",
        "safety",
        "Wikimedia Commons / IEC 60417-5019",
        "https://webstore.iec.ch/en/publication/1970",
        "IEC 60417-5019 — Protective Earth (Ground)",
    ),
    MarkSpec(
        "class_ii",
        "IEC_60417_-_Ref-No_5172.svg",
        "safety",
        "Wikimedia Commons / IEC 60417-5172",
        "https://webstore.iec.ch/en/publication/1970",
        "IEC 60417-5172 — Class II Double Insulation",
    ),
    MarkSpec(
        "indoor_only",
        "IEC_60417_-_Ref-No_5957.svg",
        "safety",
        "Wikimedia Commons / IEC 60417-5957",
        "https://webstore.iec.ch/en/publication/1970",
        "IEC 60417-5957 — For Indoor Use Only",
    ),
    # Open Source / Industry
    MarkSpec(
        "oshw",
        "Open-source-hardware-logo.svg",
        "pcb_mfg",
        "Wikimedia Commons / OSHWA Open Source Hardware",
        "https://www.oshwa.org/definition/",
        "OSHWA Open Source Hardware Definition & Logo",
    ),
    MarkSpec(
        "iso_logo",
        "ISO_logo_red.svg",
        "quality_iso",
        "Wikimedia Commons / ISO Globe Mark",
        "https://www.iso.org/iso-name-and-logo.html",
        "ISO Name and Logo Usage Policy",
    ),
)

UNAVAILABLE_MARKS: dict[str, str] = {
    "kc": (
        "No canonical Korea Certification (KC) SVG on Wikimedia Commons "
        "(File:KC.svg is a playing card; only raster KC PNGs exist on Commons)."
    ),
    "telec": "No canonical public SVG on Wikimedia Commons (only raster Giteki JPGs).",
    "rcm": "No canonical public SVG on Wikimedia Commons (only raster RCM Mark PNG).",
    "pb_free": "No standardized public-domain Pb-free silkscreen SVG on Wikimedia Commons.",
    "china_rohs_10": (
        "No EFUP_10.svg on Wikimedia Commons (EFUP_e.svg and EFUP_50.svg fetched instead)."
    ),
    "halogen_free": "No canonical public SVG on Wikimedia Commons.",
    "srrc": "No canonical public SVG on Wikimedia Commons.",
    "iso_9001": (
        "No canonical ISO 9001 certification SVG on Wikimedia Commons "
        "(ISO globe mark fetched as iso_logo)."
    ),
}


def _make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    # Avoids OpenSSL 3 TLS 1.3 unexpected-EOF handshake issues through local HTTP proxies.
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _http_get_bytes(url: str, *, retries: int = 4, timeout: int = 20) -> bytes:
    ctx = _make_ssl_context()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    curl_bin = shutil.which("curl.exe") or shutil.which("curl")
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (429, 500, 502, 503, 504):
                retry_after = exc.headers.get("Retry-After")
                delay = (
                    float(retry_after)
                    if retry_after and retry_after.isdigit()
                    else 1.5 * (attempt + 1)
                )
                time.sleep(min(delay, 10.0))
                continue
            raise
        except (urllib.error.URLError, ssl.SSLError, TimeoutError, OSError) as exc:
            last_err = exc
            if curl_bin:
                try:
                    return subprocess.check_output(
                        [curl_bin, "-fsSL", "-A", USER_AGENT, "--max-time", str(timeout), url],
                        stderr=subprocess.DEVNULL,
                    )
                except subprocess.SubprocessError as curl_exc:
                    last_err = curl_exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")


def fetch_commons_metadata(specs: tuple[MarkSpec, ...]) -> dict[str, dict[str, str]]:
    """Batch-fetch canonical download URLs and license hints from Wikimedia Commons API."""
    meta: dict[str, dict[str, str]] = {}
    batch_size = 35
    for start in range(0, len(specs), batch_size):
        batch = specs[start : start + batch_size]
        titles = "|".join(f"File:{s.commons_file}" for s in batch)
        query = urllib.parse.urlencode(
            {
                "action": "query",
                "titles": titles,
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "redirects": "1",
                "format": "json",
            }
        )
        raw = _http_get_bytes(f"{COMMONS_API}?{query}")
        payload = json.loads(raw.decode("utf-8"))
        q = payload.get("query", {})

        norm_map: dict[str, str] = {}
        for item in q.get("normalized", []):
            norm_map[item["from"]] = item["to"]
        redir_map: dict[str, str] = {}
        for item in q.get("redirects", []):
            redir_map[item["from"]] = item["to"]

        pages_by_title: dict[str, dict] = {}
        for page in q.get("pages", {}).values():
            pages_by_title[page.get("title", "")] = page

        for spec in batch:
            t = f"File:{spec.commons_file}"
            t = norm_map.get(t, t)
            t = redir_map.get(t, t)
            page = pages_by_title.get(t, {})
            if "missing" in page or not page.get("imageinfo"):
                raise RuntimeError(
                    f"Wikimedia Commons file missing for {spec.mark_id}: {spec.commons_file}"
                )
            ii = page["imageinfo"][0]
            if ii.get("mime") != "image/svg+xml":
                raise RuntimeError(
                    f"Expected image/svg+xml for {spec.mark_id} ({spec.commons_file}), "
                    f"got {ii.get('mime')}"
                )
            lic = validate_license_hint(
                (ii.get("extmetadata") or {}).get("LicenseShortName", {}).get("value", "Unknown"),
                spec.mark_id,
            )
            clean_url = ii["url"].split("?", 1)[0]
            meta[spec.mark_id] = {
                "title": t,
                "url": clean_url,
                "description_url": ii.get("descriptionurl", ""),
                "license_hint": lic,
            }
        if start + batch_size < len(specs):
            time.sleep(0.5)
    return meta


def _load_cached_metadata(specs: tuple[MarkSpec, ...]) -> dict[str, dict[str, str]] | None:
    """Reuse existing manifest provenance when all raw SVGs are already cached locally."""
    if not MANIFEST_PATH.exists():
        return None
    try:
        prev = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    prev_marks = prev.get("marks", {})
    meta: dict[str, dict[str, str]] = {}
    for spec in specs:
        entry = prev_marks.get(spec.mark_id)
        raw_path = RAW_DIR / f"{spec.mark_id}.svg"
        if not entry or entry.get("filename") != spec.commons_file or not raw_path.exists():
            return None
        lic = validate_license_hint(entry.get("license_hint", "Unknown"), spec.mark_id)
        meta[spec.mark_id] = {
            "title": f"File:{spec.commons_file}",
            "url": entry["source_url"],
            "description_url": entry.get("description_url", ""),
            "license_hint": lic,
        }
    return meta


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _parse_number(val: str | None) -> float | None:
    if not val:
        return None
    m = re.match(r"^\s*([+-]?\d*\.?\d+(?:[eE][+-]?\d+)?)", val)
    if not m:
        return None
    num = float(m.group(1))
    unit = val[m.end() :].strip().lower()
    if unit == "mm":
        return num * 3.7795275591
    if unit == "cm":
        return num * 37.795275591
    if unit == "in":
        return num * 96.0
    if unit == "pt":
        return num * 1.3333333333
    return num


def _parse_color_rgb(value: str) -> tuple[int, int, int, float] | None:
    s = value.strip().lower()
    if s in NAMED_COLORS:
        r, g, b = NAMED_COLORS[s]
        return (r, g, b, 1.0)
    if s.startswith("#"):
        hex_part = s[1:]
        if len(hex_part) == 3 and all(c in "0123456789abcdef" for c in hex_part):
            return (
                int(hex_part[0] * 2, 16),
                int(hex_part[1] * 2, 16),
                int(hex_part[2] * 2, 16),
                1.0,
            )
        if len(hex_part) == 4 and all(c in "0123456789abcdef" for c in hex_part):
            return (
                int(hex_part[0] * 2, 16),
                int(hex_part[1] * 2, 16),
                int(hex_part[2] * 2, 16),
                int(hex_part[3] * 2, 16) / 255.0,
            )
        if len(hex_part) == 6 and all(c in "0123456789abcdef" for c in hex_part):
            return (
                int(hex_part[0:2], 16),
                int(hex_part[2:4], 16),
                int(hex_part[4:6], 16),
                1.0,
            )
        if len(hex_part) == 8 and all(c in "0123456789abcdef" for c in hex_part):
            return (
                int(hex_part[0:2], 16),
                int(hex_part[2:4], 16),
                int(hex_part[4:6], 16),
                int(hex_part[6:8], 16) / 255.0,
            )
    m = RGB_FUNC_RE.fullmatch(s)
    if m:

        def _chan(tok: str) -> int:
            if tok.endswith("%"):
                return max(0, min(255, round(float(tok[:-1]) * 2.55)))
            return max(0, min(255, round(float(tok))))

        alpha = 1.0
        if m.group(4):
            a_tok = m.group(4)
            alpha = float(a_tok[:-1]) / 100.0 if a_tok.endswith("%") else float(a_tok)
        return (_chan(m.group(1)), _chan(m.group(2)), _chan(m.group(3)), alpha)
    return None


def _map_mask_color(
    value: str,
    *,
    prop: str = "fill",
    id_map: dict[str, str] | None = None,
    has_stroke: bool = False,
) -> str:
    """Convert any SVG color into SVG <mask> alpha luminance (`white`, `black`, or `none`).

    Inside an SVG <mask>:
    - `white` = opaque silkscreen ink (`currentColor` shows through)
    - `black` = true alpha-transparent cutout (PCB soldermask shows through)
    - `none`  = unpainted
    """
    raw = value.strip()
    low = raw.lower()
    if low in ("none", "transparent"):
        return "none"
    if low == "inherit":
        return "inherit"
    if low == "currentcolor":
        return "white"
    if low.startswith("url("):
        if id_map is not None:
            return URL_REF_RE.sub(
                lambda m: f"url(#{id_map.get(m.group(1), 'm_' + m.group(1))})", raw
            )
        return raw

    rgb = _parse_color_rgb(raw)
    if rgb is None:
        return "white"

    r, g, b, alpha = rgb
    if alpha <= 0.05:
        return "none"
    # White / near-white interior cutouts punch a true transparent hole in the mask.
    if r >= 240 and g >= 240 and b >= 240:
        return "black"
    # ISO 7010 warning yellow fills:
    # - When paired with a visible stroke (e.g. W001/W012 triangle), fill -> `none`.
    # - When used as an unstroked interior knockout over solid black (e.g. W004/W017/ESD),
    #   fill -> `black` (punches a true alpha-transparent hole in the mask).
    if prop == "fill" and r >= 210 and g >= 145 and b <= 85:
        return "none" if has_stroke else "black"
    # All dark / saturated ink colors become opaque `white` in the mask.
    return "white"


def _sanitize_style_css(css_text: str, id_map: dict[str, str], *, has_stroke: bool = False) -> str:
    """Normalize colors and font-sizes inside inline style="" or <style> CSS blocks for <mask>."""
    css_text = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)

    def _replace_decl(match: re.Match[str]) -> str:
        prop = match.group(1).strip().lower()
        val = match.group(2).strip()
        if prop in ("fill", "stroke", "stop-color", "color", "flood-color"):
            mapped = _map_mask_color(val, prop=prop, id_map=id_map, has_stroke=has_stroke)
            return f"{prop}:{mapped}"
        if prop == "font-size":
            num = _parse_number(val)
            if num is not None and num < 11.0:
                return "font-size:11px"
        if prop in ("clip-path", "mask", "filter"):
            val = URL_REF_RE.sub(
                lambda m: f"url(#{id_map.get(m.group(1), 'm_' + m.group(1))})", val
            )
            return f"{prop}:{val}"
        return f"{prop}:{val}"

    out = re.sub(
        r"\b(fill|stroke|stop-color|color|flood-color|font-size|clip-path|mask|filter)\s*:\s*([^;}{]+)",
        _replace_decl,
        css_text,
        flags=re.I,
    )
    out = HEX_COLOR_RE.sub(lambda m: _map_mask_color(m.group(0), prop="fill", id_map=id_map), out)
    return out


def _scope_style_rules(css_text: str, scope_id: str) -> str:
    """Scope class/tag CSS rules inside <style> to #<scope_id> so inline SVGs never leak CSS."""
    compact = re.sub(r"\s+", " ", css_text).strip()

    def _prefix_rule(match: re.Match[str]) -> str:
        selectors = [s.strip() for s in match.group(1).split(",") if s.strip()]
        scoped = ", ".join(
            s if s.startswith(f"#{scope_id}") else f"#{scope_id} {s}" for s in selectors
        )
        return f"{scoped}{{{match.group(2).strip()}}}"

    return re.sub(r"([^{}]+)\{([^{}]+)\}", _prefix_rule, compact)


def _element_has_visible_stroke(elem: ET.Element) -> bool:
    stroke = elem.attrib.get("stroke", "").strip().lower()
    if stroke and stroke not in ("none", "transparent"):
        return True
    style = elem.attrib.get("style", "")
    m = re.search(r"\bstroke\s*:\s*([^;]+)", style, re.I)
    return bool(m and m.group(1).strip().lower() not in ("", "none", "transparent"))


def _is_full_canvas_cutout_bg(elem: ET.Element, vb_w: float, vb_h: float) -> bool:
    """Detect a full-canvas solid black (originally white/yellow) background <rect> in mask."""
    if _local_tag(elem.tag) != "rect":
        return False
    if elem.attrib.get("transform"):
        return False
    fill = elem.attrib.get("fill", "").strip().lower()
    style = elem.attrib.get("style", "")
    if not fill and style:
        m = re.search(r"\bfill\s*:\s*([^;]+)", style, re.I)
        if m:
            fill = m.group(1).strip().lower()
    if fill != "black":
        return False
    if _element_has_visible_stroke(elem):
        return False
    w = _parse_number(elem.attrib.get("width"))
    h = _parse_number(elem.attrib.get("height"))
    if (
        elem.attrib.get("width", "").strip() == "100%"
        and elem.attrib.get("height", "").strip() == "100%"
    ):
        return True
    if w is not None and h is not None and vb_w > 0 and vb_h > 0:
        return w >= vb_w * 0.95 and h >= vb_h * 0.95
    return False


def _extract_viewbox(root: ET.Element) -> tuple[str, float, float, float, float]:
    vb = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    if vb:
        parts = [float(p) for p in re.split(r"[\s,]+", vb.strip()) if p]
        if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
            vb_str = " ".join(f"{p:g}" for p in parts)
            return vb_str, parts[0], parts[1], parts[2], parts[3]
    w = _parse_number(root.attrib.get("width")) or 100.0
    h = _parse_number(root.attrib.get("height")) or 100.0
    return f"0 0 {w:g} {h:g}", 0.0, 0.0, w, h


def process_svg(raw_svg: str, mark_id: str) -> tuple[str, str, float]:
    """Process an official SVG into a clean, monochrome alpha-masked silkscreen SVG.

    Wraps the exact official geometry inside `<defs><mask id="silk-m-<id>">...</mask></defs>`
    so white/yellow interior cutouts punch true alpha-transparent holes (zero white-on-white
    blobs on dark/green PCB soldermask), while ink renders in `currentColor`.

    Returns (processed_svg_text, viewBox_str, aspect_ratio).
    """
    ET.register_namespace("", SVG_NS)
    root = ET.fromstring(raw_svg)
    if _local_tag(root.tag) != "svg":
        raise ValueError(f"{mark_id}: root element is not <svg>")

    view_box, vb_x, vb_y, vb_w, vb_h = _extract_viewbox(root)
    aspect = round(vb_w / vb_h, 4)
    safe_mark = re.sub(r"[^A-Za-z0-9_-]", "_", mark_id)
    mask_id = f"silk-m-{safe_mark}"

    # Collect all id attributes and namespace them per mark so IDs never collide or match HEX_RE.
    id_map: dict[str, str] = {}
    for elem in root.iter():
        old_id = elem.attrib.get("id")
        if old_id:
            safe = f"silk-{safe_mark}-{re.sub(r'[^A-Za-z0-9_-]', '_', old_id)}"
            id_map[old_id] = safe

    def _clean_element(elem: ET.Element) -> ET.Element | None:
        local = _local_tag(elem.tag)
        if local in STRIP_TAGS:
            return None
        if elem.tag.startswith("{") and not elem.tag.startswith(f"{{{SVG_NS}}}"):
            return None

        new_elem = ET.Element(f"{{{SVG_NS}}}{local}")
        has_stroke = _element_has_visible_stroke(elem)

        for k, v in elem.attrib.items():
            if k.startswith("{"):
                ns, attr_local = k[1:].split("}", 1)
                if ns == XLINK_NS and attr_local == "href":
                    k_clean = "href"
                else:
                    continue
            else:
                k_clean = k

            if k_clean in (
                "xmlns",
                "version",
                "baseProfile",
                "enable-background",
            ) or k_clean.startswith("xmlns:"):
                continue

            if k_clean == "id":
                new_elem.attrib["id"] = id_map.get(v, f"silk-{safe_mark}-{v}")
            elif k_clean == "href":
                if v.startswith("#"):
                    ref_id = v[1:]
                    new_elem.attrib["href"] = f"#{id_map.get(ref_id, f'silk-{safe_mark}-{ref_id}')}"
            elif k_clean in ("fill", "stroke", "stop-color", "color", "flood-color"):
                new_elem.attrib[k_clean] = _map_mask_color(
                    v, prop=k_clean, id_map=id_map, has_stroke=has_stroke
                )
            elif k_clean == "style":
                cleaned_style = _sanitize_style_css(v, id_map, has_stroke=has_stroke)
                if cleaned_style.strip():
                    new_elem.attrib["style"] = cleaned_style
            elif k_clean in ("clip-path", "mask", "filter"):
                new_elem.attrib[k_clean] = URL_REF_RE.sub(
                    lambda m: f"url(#{id_map.get(m.group(1), f'silk-{safe_mark}-{m.group(1)}')})",
                    v,
                )
            elif k_clean == "font-size":
                num = _parse_number(v)
                new_elem.attrib["font-size"] = "11" if (num is not None and num < 11.0) else v
            else:
                if URL_RE.search(v):
                    continue
                new_elem.attrib[k_clean] = v

        if local == "style" and elem.text:
            new_elem.text = _scope_style_rules(_sanitize_style_css(elem.text, id_map), mask_id)
        elif elem.text and elem.text.strip():
            new_elem.text = elem.text

        for child in list(elem):
            cleaned_child = _clean_element(child)
            if cleaned_child is not None:
                if _is_full_canvas_cutout_bg(cleaned_child, vb_w, vb_h):
                    continue
                new_elem.append(cleaned_child)

        return new_elem

    # Build clean outer <svg> with <defs><mask id="silk-m-<id>">...</mask></defs>
    out_root = ET.Element(
        f"{{{SVG_NS}}}svg",
        {
            "viewBox": view_box,
            "width": f"{vb_w:g}",
            "height": f"{vb_h:g}",
        },
    )
    defs_el = ET.SubElement(out_root, f"{{{SVG_NS}}}defs")

    mask_el = ET.Element(
        f"{{{SVG_NS}}}mask",
        {
            "id": mask_id,
            "maskUnits": "userSpaceOnUse",
            "x": f"{vb_x:g}",
            "y": f"{vb_y:g}",
            "width": f"{vb_w:g}",
            "height": f"{vb_h:g}",
        },
    )
    # Default transparent background inside mask.
    ET.SubElement(
        mask_el,
        f"{{{SVG_NS}}}rect",
        {
            "x": f"{vb_x:g}",
            "y": f"{vb_y:g}",
            "width": f"{vb_w:g}",
            "height": f"{vb_h:g}",
            "fill": "black",
        },
    )

    # Wrap official geometry in <g fill="white"> so implicit SVG black inherits opaque white.
    body_attrs: dict[str, str] = {"fill": "white"}
    for root_inherit in ("fill-rule", "clip-rule", "stroke-linecap", "stroke-linejoin"):
        if root_inherit in root.attrib:
            body_attrs[root_inherit] = root.attrib[root_inherit]
    if "fill" in root.attrib:
        body_attrs["fill"] = _map_mask_color(
            root.attrib["fill"],
            prop="fill",
            id_map=id_map,
            has_stroke=_element_has_visible_stroke(root),
        )
    if "stroke" in root.attrib:
        body_attrs["stroke"] = _map_mask_color(root.attrib["stroke"], prop="stroke", id_map=id_map)
    body_g = ET.SubElement(mask_el, f"{{{SVG_NS}}}g", body_attrs)

    for child in list(root):
        local = _local_tag(child.tag)
        cleaned = _clean_element(child)
        if cleaned is None:
            continue
        if local == "defs":
            for def_item in list(cleaned):
                defs_el.append(def_item)
        elif local == "style":
            defs_el.append(cleaned)
        else:
            if _is_full_canvas_cutout_bg(cleaned, vb_w, vb_h):
                continue
            body_g.append(cleaned)

    defs_el.append(mask_el)

    ET.SubElement(
        out_root,
        f"{{{SVG_NS}}}rect",
        {
            "x": f"{vb_x:g}",
            "y": f"{vb_y:g}",
            "width": f"{vb_w:g}",
            "height": f"{vb_h:g}",
            "fill": "currentColor",
            "mask": f"url(#{mask_id})",
        },
    )

    serialized = ET.tostring(out_root, encoding="unicode")
    serialized = re.sub(r">\s+<", "><", serialized).strip()
    validate_processed_svg(serialized, mark_id)
    return serialized, view_box, aspect


def validate_processed_svg(svg_text: str, mark_id: str) -> None:
    """Enforce strict silkscreen, security, and UI-spec invariants on processed SVG."""
    if not svg_text.startswith("<svg") or not svg_text.endswith("</svg>"):
        raise ValueError(f"{mark_id}: output is not a valid <svg>...</svg> document")

    parsed = ET.fromstring(svg_text)
    shape_count = sum(1 for el in parsed.iter() if _local_tag(el.tag) in SHAPE_TAGS)
    if shape_count < 3:
        raise ValueError(f"{mark_id}: processed SVG has insufficient geometry elements")

    if f'id="silk-m-{re.sub(r"[^A-Za-z0-9_-]", "_", mark_id)}"' not in svg_text:
        raise ValueError(f"{mark_id}: missing alpha <mask> definition")

    if "<script" in svg_text.lower():
        raise ValueError(f"{mark_id}: <script> tag found in processed SVG")

    hex_hits = HEX_COLOR_RE.findall(svg_text)
    if hex_hits:
        raise ValueError(f"{mark_id}: raw hex color literal(s) found: {hex_hits[:5]}")

    for url in URL_RE.findall(svg_text):
        if url != SVG_NS:
            raise ValueError(f"{mark_id}: forbidden external URL found: {url}")

    for m in FONT_SIZE_RE.finditer(svg_text):
        if float(m.group(1)) < 11.0:
            raise ValueError(f"{mark_id}: font-size {m.group(1)} is below 11px floor")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch & process official silkscreen SVG sources.")
    parser.add_argument(
        "--force", action="store_true", help="Re-download raw SVGs even if cached locally."
    )
    args = parser.parse_args(argv)

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    # Clean up any stale SVG files whose IDs are no longer in CATALOG_SOURCES (e.g. removed kc).
    valid_ids = {s.mark_id for s in CATALOG_SOURCES}
    for folder in (RAW_DIR, PROCESSED_DIR):
        for stale in folder.glob("*.svg"):
            if stale.stem not in valid_ids:
                stale.unlink()

    commons_meta = None if args.force else _load_cached_metadata(CATALOG_SOURCES)
    if commons_meta is None:
        print(f"Querying Wikimedia Commons metadata for {len(CATALOG_SOURCES)} official marks...")
        commons_meta = fetch_commons_metadata(CATALOG_SOURCES)
    else:
        print(f"Reprocessing {len(CATALOG_SOURCES)} cached official marks with SVG <mask>...")

    prev_filenames: dict[str, str] = {}
    if MANIFEST_PATH.exists():
        try:
            prev_manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
            prev_filenames = {
                mid: str(entry.get("filename", ""))
                for mid, entry in prev_manifest.get("marks", {}).items()
            }
        except (OSError, json.JSONDecodeError):
            prev_filenames = {}

    manifest_marks: dict[str, dict] = {}
    for idx, spec in enumerate(CATALOG_SOURCES, start=1):
        meta = commons_meta[spec.mark_id]
        validate_license_hint(meta.get("license_hint"), spec.mark_id)
        raw_path = RAW_DIR / f"{spec.mark_id}.svg"
        filename_changed = prev_filenames.get(spec.mark_id) != spec.commons_file
        if args.force or filename_changed or not raw_path.exists():
            svg_bytes = _http_get_bytes(meta["url"])
            raw_path.write_bytes(svg_bytes)
            time.sleep(0.35)
        else:
            svg_bytes = raw_path.read_bytes()

        raw_text = svg_bytes.decode("utf-8", errors="replace")
        sha256 = hashlib.sha256(svg_bytes).hexdigest()
        processed_svg, view_box, aspect = process_svg(raw_text, spec.mark_id)

        out_path = PROCESSED_DIR / f"{spec.mark_id}.svg"
        out_path.write_text(processed_svg, encoding="utf-8")

        manifest_marks[spec.mark_id] = {
            "id": spec.mark_id,
            "category": spec.category,
            "source_label": spec.source_label,
            "filename": spec.commons_file,
            "source_url": meta["url"],
            "description_url": meta["description_url"],
            "spec_url": spec.spec_url,
            "spec_title": spec.spec_title,
            "sha256": sha256,
            "viewBox": view_box,
            "aspect": aspect,
            "bytes": len(processed_svg.encode("utf-8")),
            "license_hint": meta["license_hint"],
            "processed_svg": processed_svg,
        }
        print(
            f"[{idx:02d}/{len(CATALOG_SOURCES)}] {spec.mark_id:<16} "
            f"viewBox={view_box:<22} aspect={aspect:<6} bytes={len(processed_svg):<6} OK"
        )

    manifest = {
        "schema_version": 2,
        "source_repository": "Wikimedia Commons",
        "fetched_count": len(manifest_marks),
        "unavailable_count": len(UNAVAILABLE_MARKS),
        "marks": manifest_marks,
        "unavailable": UNAVAILABLE_MARKS,
    }
    MANIFEST_PATH.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"\nWrote {len(manifest_marks)} masked SVGs and manifest to {MANIFEST_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

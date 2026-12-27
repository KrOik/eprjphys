"""Package-specific manufacturer limits and verified MPN thermal evidence.

Unknown values stay explicit. Enforces:
- V1: theta_ja-only entries never fabricate 2R (theta_jb/theta_jc_top).
- V3: passive/non-semiconductor entries never emit tj_operating_max_c / tj_abs_max_c.
- V5: unknown MPNs never match by footprint alone.
- V6: exact order-code / suffix matching; abs_max_c is never promoted to operating_max_c.
"""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .ir import Component

_ME6211_URL = (
    "https://atta.szlcsc.com/upload/public/pdf/source/20250530/"
    "60CE153C45E33CC3B9EA78DF6714D2EA.pdf#page=6"
)

_EVIDENCE_DB_PATH = Path(__file__).resolve().parent / "data" / "thermal_evidence_db.json"

_UNKNOWN_MPN_TOKENS = frozenset({"", "NONE", "NULL", "N/A", "NA", "-", "UNKNOWN"})


def _norm_mpn_key(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", raw.upper())


@functools.lru_cache(maxsize=1)
def load_thermal_evidence_db() -> dict[str, dict[str, Any]]:
    """Load the runtime verified-MPN thermal evidence dictionary keyed by normalized MPN."""
    if not _EVIDENCE_DB_PATH.is_file():
        return {}
    try:
        payload = json.loads(_EVIDENCE_DB_PATH.read_text(encoding="utf-8"))
        entries = payload.get("entries")
        return entries if isinstance(entries, dict) else {}
    except Exception:
        return {}


def _extract_exact_mpn_and_footprint(component: Component) -> tuple[str, str, bool]:
    """Return (mpn_upper, footprint_upper, has_conflict)."""
    attrs = {
        re.sub(r"[ _-]", "", k.lower()): str(v).strip().upper()
        for k, v in (component.attributes or {}).items()
        if v and not str(v).startswith("=")
    }
    codes = {
        attrs[k]
        for k in ("manufacturerpart", "manufacturerpartnumber", "mpn", "制造商料号")
        if attrs.get(k) and attrs[k] not in _UNKNOWN_MPN_TOKENS
    }
    if len(codes) > 1:
        return "", "", True
    code = next(iter(codes), None) or attrs.get("型号") or attrs.get("model") or component.value
    code = (code or "").strip().upper()
    if code in _UNKNOWN_MPN_TOKENS or code.startswith("="):
        code = ""
    footprint = (component.footprint_name or component.footprint or "").strip().upper()
    return code, footprint, False


def _footprint_compatible(canonical_pkg: str | None, footprint: str) -> bool:
    """Reject obvious package-family mismatches when both canonical_pkg and footprint exist."""
    if not canonical_pkg or not footprint:
        return True
    pkg_u = canonical_pkg.upper()
    fp_u = footprint.upper()
    # Guard dimension-form QFN/DFN (e.g. QFN-4x4-EP, DFN-3.3x3.3-EP) against cross-family mismatches
    # without misparsing body width (4 in 4x4) as a 4-pin count!
    if re.match(r"^[VWUTMLF]*QFN", pkg_u):
        if re.search(r"(?<![A-Z])(?:SOT[-_ ]?(?:23|89|223)|[LT]QFP|SOIC|TSSOP|MSOP|TO[-_ ]?\d)", fp_u):
            return False
    elif re.match(r"^[PWUT]*DFN", pkg_u):
        if re.search(r"(?<![A-Z])(?:SOT[-_ ]?(?:23|89|223)|[LT]QFP|SOIC|TSSOP|MSOP|TO[-_ ]?\d)", fp_u):
            return False
    # Extract major package prefix if present in both (e.g. SOT-23 vs SOT-89, LQFP-48 vs LQFP-64)
    m_pkg = re.match(
        r"^(SOT-?23-\d|SOT-?89|SOT-?223|LQFP-?\d+|TQFP-?\d+|"
        r"QFN-?\d+(?!(?:\.\d+)?\s*[xX])|DFN-?\d+(?!(?:\.\d+)?\s*[xX])|"
        r"SOIC-?\d+|TSSOP-?\d+|MSOP-?\d+|TO-?\d+)",
        pkg_u,
    )
    if not m_pkg:
        return True
    token = m_pkg.group(1)
    # Check specific pin/family conflicts across all package families captured by m_pkg.
    if token.startswith("SOT-23-") or token.startswith("SOT23-"):
        pins = token[-1]
        if re.search(r"SOT[-_ ]?(?:89|223)", fp_u):
            return False
        m_fp = re.search(r"SOT[-_ ]?23[-_ ]?(\d+)", fp_u)
        if m_fp and m_fp.group(1) != pins:
            return False
    elif token.startswith(("SOT-89", "SOT89")):
        if re.search(r"SOT[-_ ]?(?:23|223)", fp_u):
            return False
    elif token.startswith(("SOT-223", "SOT223")):
        if re.search(r"SOT[-_ ]?(?:23|89)", fp_u):
            return False
    elif token.startswith(("LQFP", "TQFP")):
        pins = re.sub(r"\D+", "", token)
        m_fp = re.search(r"[LT]QFP[-_ ]?(\d+)", fp_u)
        if m_fp and m_fp.group(1) != pins:
            return False
    elif token.startswith("QFN"):
        pins = re.sub(r"\D+", "", token)
        m_fp = re.search(r"(?<![A-Z])QFN[-_ ]?(\d+)(?!(?:\.\d+)?\s*[xX])", fp_u)
        if m_fp and m_fp.group(1) != pins:
            return False
    elif token.startswith("DFN"):
        pins = re.sub(r"\D+", "", token)
        m_fp = re.search(r"(?<![A-Z])DFN[-_ ]?(\d+)(?!(?:\.\d+)?\s*[xX])", fp_u)
        if m_fp and m_fp.group(1) != pins:
            return False
    elif token.startswith("SOIC"):
        pins = re.sub(r"\D+", "", token)
        m_fp = re.search(r"SOIC[-_ ]?(\d+)", fp_u)
        if m_fp and m_fp.group(1) != pins:
            return False
    elif token.startswith("TSSOP"):
        pins = re.sub(r"\D+", "", token)
        m_fp = re.search(r"TSSOP[-_ ]?(\d+)", fp_u)
        if m_fp and m_fp.group(1) != pins:
            return False
    elif token.startswith("MSOP"):
        pins = re.sub(r"\D+", "", token)
        m_fp = re.search(r"MSOP[-_ ]?(\d+)", fp_u)
        if m_fp and m_fp.group(1) != pins:
            return False
    elif token.startswith("TO"):
        code_num = re.sub(r"\D+", "", token)
        m_fp = re.search(r"(?<![A-Z0-9])TO[-_ ]?(\d+)", fp_u)
        if m_fp and m_fp.group(1) != code_num:
            return False
    return True


def evidence_for(component: Component | None) -> dict[str, Any] | None:
    """Return verified exact-MPN thermal evidence entry, or None if not verified."""
    if component is None:
        return None
    code, footprint, conflict = _extract_exact_mpn_and_footprint(component)
    if conflict or not code:
        return None

    # Special strict checks for legacy exact-order-code parts with mandatory footprint guardrails
    if code == "ME6211C33M5G-N":
        if not re.search(r"(?<![A-Z0-9])SOT[-_ ]?23[-_ ]?5L?(?![A-Z0-9])", footprint):
            return None
    if code in {"STM32F103C8T6", "STM32F103C8T6TR"}:
        if not re.search(r"(?<![A-Z0-9])LQFP[-_ ]?48(?![A-Z0-9])", footprint):
            return None

    db = load_thermal_evidence_db()
    key = _norm_mpn_key(code)
    entry = db.get(key)
    if entry is None:
        return None
    if not _footprint_compatible(entry.get("canonical_package"), footprint):
        return None
    return entry


def rating_for(component: Component) -> dict[str, float | str | None]:
    """Use exact order codes and explicit footprints, never family/template guesses."""
    result: dict[str, float | str | None] = dict.fromkeys(
        (
            "pd_max_w",
            "iout_max_a",
            "iout_abs_max_a",
            "tj_operating_max_c",
            "tj_abs_max_c",
            "rating_source",
            "rating_url",
            "theta_ja_datasheet",
        )
    )
    code, footprint, conflict = _extract_exact_mpn_and_footprint(component)
    if conflict or not code:
        return result

    if code == "ME6211C33M5G-N" and re.search(
        r"(?<![A-Z0-9])SOT[-_ ]?23[-_ ]?5L?(?![A-Z0-9])", footprint
    ):
        result.update(
            pd_max_w=0.60,
            iout_max_a=0.50,
            iout_abs_max_a=0.60,
            tj_abs_max_c=150.0,
            theta_ja_datasheet=210.0,
            rating_source=(
                "Microne ME6211 V30 pp. 4, 6, 11 (SOT23-5, IOUTMAX at VIN=VOUT+1 V, TA=25 C)"
            ),
            rating_url=_ME6211_URL,
        )
        return result
    if code in {"STM32F103C8T6", "STM32F103C8T6TR"} and re.search(
        r"(?<![A-Z0-9])LQFP[-_ ]?48(?![A-Z0-9])", footprint
    ):
        # Table 9 note 4 permits higher dissipation below TA=85 C for suffix 6.
        # Do not turn its conditional 363 mW into an unconditional PD limit.
        result.update(
            tj_operating_max_c=105.0,
            tj_abs_max_c=150.0,
            theta_ja_datasheet=55.0,
            rating_source="ST DS5319 Rev 20 Tables 8, 9, 63 (LQFP48, suffix 6)",
            rating_url="https://www.st.com/resource/en/datasheet/stm32f103c8.pdf#page=38",
        )
        return result

    ev = evidence_for(component)
    if ev is None:
        return result

    # Populate verified fields while strictly honoring V3 (no tj for passives) and V6 (abs != op)
    is_passive = bool(ev.get("is_passive")) or ev.get("temp_type") != "junction"
    if not is_passive:
        if ev.get("operating_max_c") is not None and ev.get("temp_limit_status") != "abs_max_only":
            result["tj_operating_max_c"] = float(ev["operating_max_c"])
        if ev.get("abs_max_c") is not None:
            result["tj_abs_max_c"] = float(ev["abs_max_c"])
    if ev.get("pd_max_w") is not None:
        result["pd_max_w"] = float(ev["pd_max_w"])
    if ev.get("iout_max_a") is not None:
        result["iout_max_a"] = float(ev["iout_max_a"])
    if ev.get("iout_abs_max_a") is not None:
        result["iout_abs_max_a"] = float(ev["iout_abs_max_a"])
    if ev.get("theta_ja_c_per_w") is not None:
        result["theta_ja_datasheet"] = float(ev["theta_ja_c_per_w"])

    sources = ev.get("sources") or []
    if sources:
        s0 = sources[0]
        parts = [
            p
            for p in (
                ev.get("manufacturer"),
                s0.get("document_id"),
                s0.get("revision"),
                s0.get("page_or_table"),
            )
            if p
        ]
        result["rating_source"] = " ".join(str(p) for p in parts) or f"{ev.get('mpn')} datasheet"
        if s0.get("url"):
            result["rating_url"] = str(s0["url"])
    return result

"""Package-specific manufacturer limits. Unknown values stay explicit."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ir import Component

_ME6211_URL = (
    "https://atta.szlcsc.com/upload/public/pdf/source/20250530/"
    "60CE153C45E33CC3B9EA78DF6714D2EA.pdf#page=6"
)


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
    attrs = {
        re.sub(r"[ _-]", "", k.lower()): str(v).strip().upper()
        for k, v in component.attributes.items()
        if v and not str(v).startswith("=")
    }
    codes = {
        attrs[k]
        for k in ("manufacturerpart", "manufacturerpartnumber", "mpn", "制造商料号")
        if attrs.get(k)
    }
    if len(codes) > 1:
        return result
    code = next(iter(codes), None) or attrs.get("型号") or attrs.get("model") or component.value
    code = (code or "").strip().upper()
    footprint = (component.footprint_name or component.footprint or "").strip().upper()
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
    elif code in {"STM32F103C8T6", "STM32F103C8T6TR"} and re.search(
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

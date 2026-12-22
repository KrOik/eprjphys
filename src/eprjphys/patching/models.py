"""Additive layout patch definitions."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from eprjphys.core.payload import PREC_DRC_MM, PREC_MM, compact_value


class PatchKind(StrEnum):
    WIDEN_TRACE = "widen_trace"
    SHOVE_TRACE = "shove_trace"
    ADD_COPPER_STRAP = "add_copper_strap"
    FIT_MLCC = "fit_mlcc"
    ADD_THERMAL_VIA = "add_thermal_via"
    ADD_CURRENT_VIA = "add_current_via"
    ADD_PAD_VIA = "add_pad_via"
    ADD_STITCHING_VIA = "add_stitching_via"
    MEANDER_TRACE = "meander_trace"
    MOVE_STITCHING_VIA = "move_stitching_via"
    ADD_KEEPOUT_REGION = "add_keepout_region"
    SPLIT_ESD_BYPASS = "split_esd_bypass"
    ADD_TEARDROP_POUR = "add_teardrop_pour"
    ROUTE_ANCHOR_SPAN = "route_anchor_span"


# Temporary release gate. Keep in sync with the iframe and native task module.
TRACE_WIDENING_ENABLED = False


def widening_disabled(kind: str) -> bool:
    return not TRACE_WIDENING_ENABLED and kind in (PatchKind.WIDEN_TRACE, PatchKind.SHOVE_TRACE)


@dataclass(frozen=True, slots=True)
class AdditivePatch:
    patch_id: str
    kind: PatchKind
    net: str
    layer: str
    params: dict[str, Any] = field(default_factory=dict)
    rationale: str = ""
    fallback_advice: str = (
        "Dense routing blocked automatic edit; consider thickening copper or adjusting stackup."
    )

    def to_compact_dict(
        self,
        *,
        include_rationale: bool = False,
        include_fallback: bool = False,
    ) -> dict[str, Any]:
        """Return a canonical, quantized compact dict omitting redundant/null fields."""
        raw_params = dict(self.params)
        start_l = raw_params.get("start_layer")
        end_l = raw_params.get("end_layer")
        if start_l and end_l and self.layer == f"{start_l}->{end_l}":
            raw_params.pop("start_layer", None)
            raw_params.pop("end_layer", None)

        # Do not round nH, uF, or lossless route/meander/via/keepout/esd edit ledgers.
        compact_params = (
            raw_params
            if self.kind
            in {
                PatchKind.FIT_MLCC,
                PatchKind.MEANDER_TRACE,
                PatchKind.MOVE_STITCHING_VIA,
                PatchKind.ADD_KEEPOUT_REGION,
                PatchKind.SPLIT_ESD_BYPASS,
                PatchKind.ADD_TEARDROP_POUR,
                PatchKind.ROUTE_ANCHOR_SPAN,
            }
            or "routes_mm" in raw_params
            or "meander_edits" in raw_params
            else compact_value(
                raw_params,
                omit_none=True,
                omit_empty=True,
                float_decimals=PREC_DRC_MM if raw_params.get("resolved_finding_ids") else PREC_MM,
            )
        )
        out: dict[str, Any] = {
            "patch_id": self.patch_id,
            "kind": self.kind.value,
            "net": self.net,
            "layer": self.layer,
        }
        if compact_params:
            out["params"] = compact_params
        if include_rationale and self.rationale:
            out["rationale"] = self.rationale
        if include_fallback and self.fallback_advice:
            out["fallback_advice"] = self.fallback_advice
        return out

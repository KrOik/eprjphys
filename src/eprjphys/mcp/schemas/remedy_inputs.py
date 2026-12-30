"""Structured virtual edits and comparison inputs."""

from typing import Annotated, Literal

from pydantic import Field, StrictFloat, StrictInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from eprjphys.core.units import MIL_TO_MM
from eprjphys.mcp.schemas.common import McpRequestModel

Number = Annotated[StrictFloat, Field(allow_inf_nan=False)]
Positive = Annotated[Number, Field(gt=0)]
Index = Annotated[StrictInt, Field(ge=0)]
Name = Annotated[str, Field(min_length=1)]
Point = Annotated[list[Number], Field(min_length=2, max_length=2)]
Segment = Annotated[list[Point], Field(min_length=2, max_length=2)]
Package = Literal["0201", "0402", "0603", "0805", "1206", "1210"]
LineKind = Literal["widen_trace", "shove_trace", "add_copper_strap"]
ViaKind = Literal["add_thermal_via", "add_current_via", "add_stitching_via"]


class PdnOptions(McpRequestModel):
    band_hz: list[Annotated[Positive, Field(le=1e12)]] | None = Field(
        None, min_length=2, max_length=2, description="Ascending [f_min, f_max] (Hz)."
    )
    points: StrictInt | None = Field(
        None, ge=3, le=8193, description="Sweep points."
    )
    source_r_ohm: Positive | None = Field(None, description="Source R (ohm).")
    source_l_nh: Annotated[Number, Field(ge=0)] | None = Field(
        None, description="Source L (nH)."
    )

    @field_validator("band_hz")
    @classmethod
    def check_band(cls, value):
        if value is not None and value[0] >= value[1]:
            raise ValueError("Specify increasing frequencies.")
        return value


class CapacitorModel(McpRequestModel):
    manufacturer: Name = Field(description="Manufacturer.")
    package: Package = Field(description="EIA package.")
    nominal_f: Positive = Field(description="Nominal C (F).")
    rated_v: Positive = Field(description="Rated V.")
    esr_ohm: Positive = Field(description="ESR (ohm).")
    esl_h: Positive = Field(description="ESL (H).")
    dielectric: Name = Field(description="Dielectric.")
    tolerance: Number | str | None = Field(None, description="Tolerance.")
    bias_curve: list[Point] | None = Field(
        None, description="[V_frac, C_ratio] points."
    )
    temperature_curve: list[Point] | None = Field(
        None, description="[C, C_ratio] points."
    )
    kappa_rated: Number | None = Field(None, description="C ratio at rated V.")
    aging_pct_decade: Number | None = Field(None, description="Aging (%/decade).")
    hours: Positive | None = Field(None, description="Aging hours.")
    part: str | None = Field(None, description="Part ID.")

    @field_validator("bias_curve", "temperature_curve")
    @classmethod
    def check_curve(cls, points):
        if points and (
            any(y <= 0 for _, y in points)
            or any(a[0] >= b[0] for a, b in zip(points, points[1:], strict=False))
        ):
            raise ValueError("Use increasing abscissas and positive capacitance ratios.")
        return points

    @model_validator(mode="after")
    def check_bias(self):
        if (
            self.dielectric.upper() not in ("NP0", "C0G")
            and not self.bias_curve
            and self.kappa_rated is None
        ):
            raise ValueError("Specify bias_curve or kappa_rated for this dielectric.")
        return self


class CandidatePatch(McpRequestModel):
    kind: LineKind | ViaKind | Literal["fit_mlcc"] | None = Field(
        None, description="Edit kind (trace_index implies widen_trace)."
    )
    patch_id: Name | None = Field(None, max_length=128, description="Patch ID.")
    net: Name | None = Field(None, description="Net.")
    layer: Name | None = Field(None, description="Copper layer.")
    x_mm: Number | None = Field(None, description="X (mm).")
    y_mm: Number | None = Field(None, description="Y (mm).")
    drill_mm: Positive | None = Field(None, description="Drill (mm).")
    pad_mm: Positive | None = Field(None, description="Pad (mm).")
    start_layer: Name | None = Field(None, description="Start layer.")
    end_layer: Name | None = Field(None, description="End layer.")
    trace_index: Index | None = Field(None, description="0-based trace index.")
    target_width_mm: Positive | None = Field(None, description="Target width (mm).")
    start_mm: Point | None = Field(None, description="Start [x, y] (mm).")
    end_mm: Point | None = Field(None, description="End [x, y] (mm).")
    refdes: Name | None = Field(None, description="Cap refdes.")
    mpn: Name | None = Field(None, max_length=128, description="MPN.")

    @model_validator(mode="before")
    @classmethod
    def reject_replay_record(cls, value):
        if isinstance(value, dict) and ("params" in value or "target_object" in value):
            raise PydanticCustomError(
                "renamed_argument",
                "Replay patch_refs or resend the original candidate_patches.",
            )
        return value

    @model_validator(mode="after")
    def require_kind(self):
        if self.kind is None and self.trace_index is None:
            raise ValueError("Specify kind or trace_index.")
        return self


class CandidateVia(McpRequestModel):
    x_mm: Number = Field(description="X (mm).")
    y_mm: Number = Field(description="Y (mm).")
    net: Name | None = Field(None, description="Via net.")
    drill_mm: Positive | None = Field(None, description="Drill (mm).")
    pad_mm: Positive | None = Field(None, description="Pad (mm).")
    start_layer: Name | None = Field(None, description="Start layer.")
    end_layer: Name | None = Field(None, description="End layer.")

    @model_validator(mode="before")
    @classmethod
    def reject_legacy_geometry(cls, value):
        if isinstance(value, dict):
            if "kind" in value or "params" in value:
                raise PydanticCustomError(
                    "renamed_argument",
                    "Use candidate_patches in mm or replay patch_refs.",
                )
            if any(k.endswith("_mil") for k in value if isinstance(k, str)):
                raise PydanticCustomError(
                    "renamed_argument",
                    f"Use x_mm, y_mm, drill_mm and pad_mm. Multiply mils by {MIL_TO_MM}.",
                )
        return value


class DropMetrics(McpRequestModel):
    max_drop_mv: Number | None = Field(None, description="Max drop (mV).")
    drop_mv: Number | None = Field(None, description="Drop (mV).")
    delta_drop_mv: Number | None = Field(None, description="After-before (mV).")
    net_drop_mv: dict[str, Number] | None = Field(None, description="Drop (mV) by rail.")


class TrialConditions(McpRequestModel):
    dx_mm: Positive | None = Field(None, description="Grid dx (mm).")
    dy_mm: Positive | None = Field(None, description="Grid dy (mm).")
    grid_lower_mm: Point | None = Field(None, description="Grid origin (mm).")
    current_a: Number | None = Field(None, description="Current (A).")
    voltage_v: Number | None = Field(None, description="Voltage (V).")
    ambient_temp_c: Number | None = Field(None, description="Ambient (C).")
    coupled: bool | None = Field(None, description="Coupled thermal.")
    source_refs: list[Name] | None = Field(None, description="Source refdes.")
    sink_refs: list[Name] | None = Field(None, description="Load refdes.")
    stackup_preset: Name | None = Field(None, description="Stackup ID.")
    sink_currents: dict[str, Number] | None = Field(None, description="Sink I (A).")
    sink_weights: dict[str, Number] | None = Field(None, description="Sink weights.")
    device_powers_w: dict[str, Number] | None = Field(None, description="Device W.")
    skipped_sinks: list[str] | None = Field(None, description="Skipped loads.")
    mesh_check: str | None = Field(None, description="Mesh check.")
    return_path_checked: bool | None = Field(None, description="Return checked.")
    loop_drop_computed: bool | None = Field(None, description="Loop drop solved.")


class ExpectedDelta(DropMetrics, TrialConditions):
    net: Name | None = Field(None, description="Rail net.")
    board_fingerprint: Name | None = Field(None, description="Baseline fingerprint.")
    mode: str | None = Field(None, description="Source mode.")
    delta: DropMetrics | None = Field(None, description="After-before drop.")
    before: DropMetrics | None = Field(None, description="Before drop.")
    baseline: DropMetrics | None = Field(None, description="Alias for before.")
    after: DropMetrics | None = Field(None, description="After drop.")
    baseline_drop_mv: Number | None = Field(None, description="Via study before (mV).")
    updated_drop_mv: Number | None = Field(None, description="Via study after (mV).")
    whatif_status: str | None = Field(None, description="What-if status.")
    trial_conditions: TrialConditions | None = Field(
        None, description="Trial conditions."
    )

    @model_validator(mode="after")
    def check_prediction(self):
        if self.mode == "dc_via_study":
            if self.baseline_drop_mv is None or self.updated_drop_mv is None:
                raise ValueError("Provide baseline_drop_mv and updated_drop_mv.")
        elif self.mode == "joint_synthesis":
            if not (
                (self.before or self.baseline)
                and (self.before or self.baseline).net_drop_mv
                and self.after
                and self.after.net_drop_mv
            ):
                raise ValueError("Provide before and after net_drop_mv.")
        else:
            values = self.delta or self
            if (
                values.max_drop_mv is None
                and values.drop_mv is None
                and values.delta_drop_mv is None
            ):
                raise ValueError("Provide the predicted drop change in mV.")
        return self


class PatchStatus(McpRequestModel):
    patch_id: Name | None = Field(None, description="Patch ID.")
    kind: Name | None = Field(None, description="Edit kind.")
    net: Name | None = Field(None, description="Net.")
    layer: Name | None = Field(None, description="Layer.")
    status: Name | None = Field(None, description="Status.")
    new_drc_errors: Index | None = Field(None, description="New DRC errors.")
    summary: str | None = Field(None, description="Note.")

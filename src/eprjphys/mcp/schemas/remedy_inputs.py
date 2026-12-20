"""Structured virtual edits and comparison inputs."""

from typing import Annotated, Literal

from pydantic import Field, StrictFloat, StrictInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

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
        None, min_length=2, max_length=2, description="Ascending frequency limits in Hz."
    )
    points: StrictInt | None = Field(
        None, ge=3, le=8193, description="Number of frequency samples."
    )
    source_r_ohm: Positive | None = Field(None, description="Source resistance in ohms.")
    source_l_nh: Annotated[Number, Field(ge=0)] | None = Field(
        None, description="Source inductance in nH."
    )

    @field_validator("band_hz")
    @classmethod
    def check_band(cls, value):
        if value is not None and value[0] >= value[1]:
            raise ValueError("Specify increasing frequencies.")
        return value


class CapacitorModel(McpRequestModel):
    manufacturer: Name = Field(description="Part manufacturer.")
    package: Package = Field(description="EIA case size.")
    nominal_f: Positive = Field(description="Nominal capacitance in F.")
    rated_v: Positive = Field(description="Voltage rating in V.")
    esr_ohm: Positive = Field(description="Series resistance in ohms.")
    esl_h: Positive = Field(description="Series inductance in H.")
    dielectric: Name = Field(description="Dielectric code.")
    tolerance: Number | str | None = Field(None, description="Capacitance tolerance.")
    bias_curve: list[Point] | None = Field(
        None, description="Voltage fraction and capacitance ratio pairs."
    )
    temperature_curve: list[Point] | None = Field(
        None, description="Temperature (C) and capacitance ratio pairs."
    )
    kappa_rated: Number | None = Field(None, description="Capacitance ratio at rated voltage.")
    aging_pct_decade: Number | None = Field(None, description="Aging loss per decade in percent.")
    hours: Positive | None = Field(None, description="Elapsed aging time in hours.")
    part: str | None = Field(None, description="Model part identifier.")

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
        None, description="Edit type. A trace index implies widen_trace."
    )
    patch_id: Name | None = Field(None, max_length=128, description="Unique patch ID.")
    net: Name | None = Field(None, description="Edited net.")
    layer: Name | None = Field(None, description="Copper layer for coordinate-based edits.")
    x_mm: Number | None = Field(None, description="Site X in mm.")
    y_mm: Number | None = Field(None, description="Site Y in mm.")
    drill_mm: Positive | None = Field(None, description="Via drill diameter in mm.")
    pad_mm: Positive | None = Field(None, description="Via pad diameter in mm.")
    start_layer: Name | None = Field(None, description="First via layer.")
    end_layer: Name | None = Field(None, description="Last via layer.")
    trace_index: Index | None = Field(None, description="Zero-based source trace index.")
    target_width_mm: Positive | None = Field(None, description="Requested trace width in mm.")
    start_mm: Point | None = Field(None, description="Trace start [x,y] in mm.")
    end_mm: Point | None = Field(None, description="Trace end [x,y] in mm.")
    refdes: Name | None = Field(None, description="Capacitor designator.")
    mpn: Name | None = Field(None, max_length=128, description="Manufacturer part number.")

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
    x_mm: Number = Field(description="Via X in mm.")
    y_mm: Number = Field(description="Via Y in mm.")
    net: Name | None = Field(None, description="Via net, defaulting to the solved rail.")
    drill_mm: Positive | None = Field(None, description="Drill diameter in mm.")
    pad_mm: Positive | None = Field(None, description="Pad diameter in mm.")
    start_layer: Name | None = Field(None, description="First via layer.")
    end_layer: Name | None = Field(None, description="Last via layer.")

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
                    "Use x_mm, y_mm, drill_mm and pad_mm. Multiply mils by 0.0254.",
                )
        return value


class DropMetrics(McpRequestModel):
    max_drop_mv: Number | None = Field(None, description="Maximum voltage drop in mV.")
    drop_mv: Number | None = Field(None, description="Voltage drop in mV.")
    delta_drop_mv: Number | None = Field(None, description="After minus before in mV.")
    net_drop_mv: dict[str, Number] | None = Field(None, description="Per-rail drop in mV.")


class TrialConditions(McpRequestModel):
    dx_mm: Positive | None = Field(None, description="Grid pitch X in mm.")
    dy_mm: Positive | None = Field(None, description="Grid pitch Y in mm.")
    grid_lower_mm: Point | None = Field(None, description="Grid origin in mm.")
    current_a: Number | None = Field(None, description="Rail load in A.")
    voltage_v: Number | None = Field(None, description="Rail voltage in V.")
    ambient_temp_c: Number | None = Field(None, description="Ambient temperature in C.")
    coupled: bool | None = Field(None, description="Electrothermal coupling.")
    source_refs: list[Name] | None = Field(None, description="Source designators.")
    sink_refs: list[Name] | None = Field(None, description="Load designators.")
    stackup_preset: Name | None = Field(None, description="Stackup ID.")
    sink_currents: dict[str, Number] | None = Field(None, description="Load currents in A.")
    sink_weights: dict[str, Number] | None = Field(None, description="Load sharing weights.")
    device_powers_w: dict[str, Number] | None = Field(None, description="Component powers in W.")
    skipped_sinks: list[str] | None = Field(None, description="Unsolved loads.")
    mesh_check: str | None = Field(None, description="Mesh verification status.")
    return_path_checked: bool | None = Field(None, description="Return path scan completed.")
    loop_drop_computed: bool | None = Field(None, description="Loop voltage drop solved.")


class ExpectedDelta(DropMetrics, TrialConditions):
    net: Name | None = Field(None, description="Predicted rail.")
    board_fingerprint: Name | None = Field(None, description="Baseline fingerprint.")
    mode: str | None = Field(None, description="Prediction source mode.")
    delta: DropMetrics | None = Field(None, description="Predicted after-minus-before drop.")
    before: DropMetrics | None = Field(None, description="Baseline voltage drop.")
    baseline: DropMetrics | None = Field(None, description="Alias for before.")
    after: DropMetrics | None = Field(None, description="Post-edit rail drops.")
    baseline_drop_mv: Number | None = Field(None, description="Via study baseline in mV.")
    updated_drop_mv: Number | None = Field(None, description="Via study updated drop in mV.")
    whatif_status: str | None = Field(None, description="Virtual patch application status.")
    trial_conditions: TrialConditions | None = Field(
        None, description="Predicted operating conditions."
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
    kind: Name | None = Field(None, description="Applied edit kind.")
    net: Name | None = Field(None, description="Edited net.")
    layer: Name | None = Field(None, description="Edited layer.")
    status: Name | None = Field(None, description="Application result.")
    new_drc_errors: Index | None = Field(None, description="Additional DRC errors.")
    summary: str | None = Field(None, description="Short report annotation.")

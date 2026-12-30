"""Transport-agnostic Pydantic v2 thermal solve input schemas shared by CLI and MCP.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) in this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    StrictFloat,
    model_validator,
)


class _StrictInputModel(BaseModel):
    """Strict input base model matching MCP request validation semantics."""

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        populate_by_name=True,
        str_strip_whitespace=False,
    )


class ThermalEdgeClampInput(_StrictInputModel):
    """Dirichlet edge-clamp strip boundary condition for thermal solves."""

    start_mm: list[float] = Field(min_length=2, max_length=2, description="Start [x, y] (mm).")
    end_mm: list[float] = Field(min_length=2, max_length=2, description="End [x, y] (mm).")
    strip_width_mm: float = Field(gt=0.0, le=500.0, description="Strip half-width (mm).")
    temperature_c: float = Field(ge=-270.0, le=500.0, description="Clamp temp (C).")
    layers: list[str] | None = Field(default=None, description="Optional target copper layers.")


class ChassisContactInput(_StrictInputModel):
    """Robin chassis / cold-plate thermal contact region."""

    name: str = Field(min_length=1, description="Contact name.")
    sink_temp_c: float = Field(ge=-270.0, le=500.0, description="Chassis sink temp (C).")
    layer: str | None = Field(default=None, description="Single target layer.")
    layers: list[str] | None = Field(default=None, description="Multiple target layers.")
    rect_mm: list[float] | None = Field(
        default=None, min_length=4, max_length=4, description="Rect [cx, cy, w, h] (mm)."
    )
    circle_mm: list[float] | None = Field(
        default=None, min_length=3, max_length=3, description="Circle [cx, cy, r] (mm)."
    )
    polygon_mm: list[list[float]] | None = Field(
        default=None, min_length=3, description="Polygon [[x, y], ...] (mm)."
    )
    r_tim_m2k_per_w: float | None = Field(
        default=None, gt=0.0, le=10.0, description="TIM area resistance (m^2*K/W)."
    )
    conductance_w_per_k: float | None = Field(
        default=None, gt=0.0, le=10000.0, description="Lumped conductance (W/K)."
    )

    @model_validator(mode="after")
    def _validate_contact(self) -> "ChassisContactInput":
        n_geom = (
            int(self.rect_mm is not None)
            + int(self.circle_mm is not None)
            + int(self.polygon_mm is not None)
        )
        if n_geom != 1:
            raise ValueError("Specify exactly one of rect_mm, circle_mm, or polygon_mm.")
        if self.rect_mm is not None and (self.rect_mm[2] <= 0.0 or self.rect_mm[3] <= 0.0):
            raise ValueError("rect_mm width and height must be positive.")
        if self.circle_mm is not None and self.circle_mm[2] <= 0.0:
            raise ValueError("circle_mm radius must be positive.")
        if self.polygon_mm is not None and any(len(pt) != 2 for pt in self.polygon_mm):
            raise ValueError("polygon_mm vertices must each be [x, y].")
        if (self.r_tim_m2k_per_w is not None) == (self.conductance_w_per_k is not None):
            raise ValueError("Specify exactly one of r_tim_m2k_per_w or conductance_w_per_k.")
        return self


class ThermalTrialDeviceSpec(_StrictInputModel):
    """Device heat-source and JEDEC 2R override entry for `eprjphys_power_thermal_solve`."""

    refdes: str = Field(min_length=1, description="Refdes.")
    dissipation_w: float | None = Field(
        default=None, ge=0.0, le=100000.0, strict=True, description="Device heat (W)."
    )
    output_current_a: float | None = Field(
        default=None, ge=0.0, le=100000.0, strict=True, description="LDO Iout (A)."
    )
    operating_current_a: float | None = Field(
        default=None, gt=0, strict=True, description="Actual device load (A), RMS for I²R."
    )
    operating_voltage_v: float | None = Field(
        default=None, gt=0, strict=True, description="Voltage at a single-rail load (V)."
    )
    resistance_ohm: float | None = Field(
        default=None, gt=0, strict=True, description="Series resistance or RDS(on) (Ω)."
    )
    package_family: str | None = Field(default=None, description="Package family.")
    footprint_size_mm: list[float] | None = Field(
        default=None, min_length=2, max_length=2, description="Body [w, h] (mm)."
    )
    layer: str | None = Field(default=None, description="Layer.")
    theta_ja_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Rja (C/W)."
    )
    theta_jb_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Rjb (C/W)."
    )
    theta_jc_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Rjc (C/W)."
    )
    heatsink_rth_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Heatsink Rth (C/W)."
    )
    tj_max_c: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Max Tj (C)."
    )
    pad_heat_only: bool = Field(default=False, description="Pad heat only.")
    use_package_model: bool = Field(default=False, description="Use a documented 2R model.")
    thermal_model_source: str | None = Field(
        default=None, max_length=512, description="Model source."
    )


class ThermalSolveOptions(_StrictInputModel):
    """Typed thermal solve options shared between CLI (`--config`) and MCP requests."""

    devices: list[ThermalTrialDeviceSpec] | None = Field(
        default=None, description="Selected heat sources. Omit for enabled catalog inputs."
    )
    ambient_temp_c: float = Field(default=25.0, ge=-40.0, le=150.0, description="Ambient (C).")
    dx_mm: float = Field(default=0.5, ge=0.05, le=5.0, description="Pitch (mm).")
    convection: Literal["horizontal", "vertical", "forced", "constant", "vacuum"] = Field(
        default="horizontal", description="Convection."
    )
    airflow: float | None = Field(
        default=None,
        ge=0.0,
        le=50.0,
        validation_alias=AliasChoices("airflow", "airflow_m_per_s"),
        description="Airflow (m/s).",
    )
    airflow_side: Literal["both", "top", "bottom"] = Field(
        default="both", description="Air side."
    )
    airflow_char_length_mm: float | None = Field(
        default=None, ge=1.0, le=2000.0, description="Char L (mm)."
    )
    h_conv_top_w_per_m2k: float | None = Field(
        default=None, ge=0.0, le=2000.0, description="Top h."
    )
    h_conv_bottom_w_per_m2k: float | None = Field(
        default=None, ge=0.0, le=2000.0, description="Bot h."
    )
    radiation: bool = Field(default=True, description="Radiation.")
    emissivity: float = Field(default=0.85, ge=0.0, le=1.0, description="Emissivity.")
    radiation_sink_temp_c: float | None = Field(
        default=None, ge=-270.0, le=500.0, description="Rad sink (C)."
    )
    edge_clamps: list[ThermalEdgeClampInput] | None = Field(
        default=None, description="Edge clamps."
    )
    chassis_contacts: list[ChassisContactInput] | None = Field(
        default=None, description="Chassis contacts."
    )
    copper: bool = Field(default=True, description="Copper.")
    vias: bool = Field(default=True, description="Vias.")
    edge_cooling: bool = Field(default=True, description="Edge cooling.")
    connector_cooling: bool = Field(default=False, description="Conn cooling.")
    connector_conductance_w_per_k: dict[str, NonNegativeFloat] | None = Field(
        default=None, description="Conn G (W/K)."
    )
    small_board_convection: bool | None = Field(
        default=None, description="Plate correlation."
    )
    joule: bool = Field(default=False, strict=True, description="Add copper heat at current_a.")
    net: str | None = Field(default=None, description="Rail net.")
    voltage_v: float | None = Field(default=None, gt=0.0, description="Rail V.")
    current_a: float | None = Field(
        default=None, gt=0.0, strict=True, description="Actual rail current for Joule heat (A)."
    )
    source_refs: list[str] | None = Field(default=None, description="Sources.")
    sink_refs: list[str] | None = Field(default=None, description="Loads.")
    sink_currents: dict[str, StrictFloat] | None = Field(None, description="Sink I (A).")
    sink_weights: dict[str, StrictFloat] | None = Field(None, description="Sink weights.")
    mesh_check: bool = Field(default=False, description="Mesh check.")
    mesh_tolerance_c: float = Field(default=1.0, ge=0.01, le=5.0, description="Mesh tol (C).")
    all_layers: bool = Field(default=False, description="All layers.")
    include_fields: bool = Field(default=False, description="2D fields.")


__all__ = [
    "ChassisContactInput",
    "ThermalEdgeClampInput",
    "ThermalSolveOptions",
    "ThermalTrialDeviceSpec",
]

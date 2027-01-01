"""Transport-agnostic Pydantic v2 thermal solve input schemas shared by CLI and MCP.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) in this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    StrictFloat,
    model_validator,
)

from eprjphys.core.path_anchoring import PATH_KIND_PATH_LIST, path_extra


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
    layers: list[str] | None = Field(default=None, description="Target layers.")


class ChassisContactInput(_StrictInputModel):
    """Robin chassis / cold-plate thermal contact region."""

    name: str = Field(min_length=1, description="Name.")
    sink_temp_c: float = Field(ge=-270.0, le=500.0, description="Sink (C).")
    layer: str | None = Field(default=None, description="Layer.")
    layers: list[str] | None = Field(default=None, description="Layers.")
    rect_mm: list[float] | None = Field(
        default=None, min_length=4, max_length=4, description="[cx,cy,w,h] mm."
    )
    circle_mm: list[float] | None = Field(
        default=None, min_length=3, max_length=3, description="[cx,cy,r] mm."
    )
    polygon_mm: list[list[float]] | None = Field(
        default=None, min_length=3, description="[[x,y],..] mm."
    )
    r_tim_m2k_per_w: float | None = Field(
        default=None, gt=0.0, le=10.0, description="R_tim (m2K/W)."
    )
    conductance_w_per_k: float | None = Field(
        default=None, gt=0.0, le=10000.0, description="G (W/K)."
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


class PowerWaveformSpec(_StrictInputModel):
    """Dimensionless per-device or rail power waveform multiplier over time."""

    type: Literal[
        "constant", "step", "pulse", "duty_cycle", "cooldown", "piecewise_linear"
    ] = Field(default="constant", description="Shape.")
    scale: float = Field(default=1.0, ge=0.0, le=1000.0, description="Scale.")
    on_scale: float | None = Field(default=None, ge=0.0, le=1000.0, description="ON.")
    off_scale: float = Field(default=0.0, ge=0.0, le=1000.0, description="OFF.")
    t_on_s: float | None = Field(default=None, ge=0.0, description="t_on (s).")
    t_off_s: float | None = Field(default=None, ge=0.0, description="t_off (s).")
    t_start_s: float | None = Field(default=None, ge=0.0, description="t_start (s).")
    t_end_s: float | None = Field(default=None, ge=0.0, description="t_end (s).")
    pulse_width_s: float | None = Field(default=None, gt=0.0, description="Width (s).")
    period_s: float | None = Field(default=None, gt=0.0, description="Period (s).")
    duty: float | None = Field(default=None, ge=0.0, le=1.0, description="Duty [0,1].")
    phase_s: float = Field(default=0.0, ge=0.0, description="Phase (s).")
    points: list[list[float]] | None = Field(
        default=None, description="[t_s,scale] knots."
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_frontend_keys(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "type" not in out and "kind" in out:
            out["type"] = out.pop("kind")
        if "off_scale" not in out and "idle_scale" in out:
            out["off_scale"] = out.pop("idle_scale")
        if "duty" not in out and "duty_cycle" in out:
            out["duty"] = out.pop("duty_cycle")
        if out.get("type") == "step" and "t_on_s" not in out and "t_start_s" in out:
            out["t_on_s"] = out.pop("t_start_s")
        return out

    @model_validator(mode="after")
    def _validate_waveform(self) -> "PowerWaveformSpec":
        if self.type == "duty_cycle":
            if self.period_s is None:
                raise ValueError("duty_cycle waveform requires period_s > 0.")
        elif self.type == "pulse":
            t_start = 0.0 if self.t_start_s is None else self.t_start_s
            if self.t_end_s is not None and self.t_end_s <= t_start:
                raise ValueError("pulse waveform requires t_end_s > t_start_s.")
            if self.t_end_s is None and self.pulse_width_s is None:
                raise ValueError("pulse waveform requires pulse_width_s or t_end_s.")
        elif self.type == "piecewise_linear":
            if not self.points or len(self.points) < 2:
                raise ValueError("piecewise_linear waveform requires at least 2 [time_s, scale] points.")
            prev_t = -1.0
            for pt in self.points:
                if len(pt) != 2:
                    raise ValueError("Each piecewise_linear point must be [time_s, scale].")
                t_val, s_val = float(pt[0]), float(pt[1])
                if t_val < 0.0 or s_val < 0.0:
                    raise ValueError("piecewise_linear times and scales must be non-negative.")
                if prev_t >= 0.0 and t_val <= prev_t:
                    raise ValueError("piecewise_linear times must be strictly increasing.")
                prev_t = t_val
        return self


class ThermalTransientOptions(_StrictInputModel):
    """Typed transient solve configuration block when ``mode='transient'``."""

    duration_s: float = Field(default=60.0, gt=0.0, le=86400.0, description="Duration (s).")
    dt_s: float | None = Field(default=None, gt=0.0, le=86400.0, description="dt (s).")
    n_steps: int | None = Field(default=None, ge=1, le=500, description="Steps.")
    time_grid_mode: Literal["piecewise_uniform", "uniform"] = Field(
        default="piecewise_uniform", description="Grid mode."
    )
    initial_state: Literal["ambient", "scalar", "steady_preheat"] = Field(
        default="ambient", description="Init state."
    )
    initial_temp_c: float | None = Field(
        default=None, ge=-40.0, le=300.0, description="Init T (C)."
    )
    max_snapshots: int = Field(
        default=12, ge=0, le=24, description="Max snapshots."
    )
    use_default_junction_capacitance: bool = Field(
        default=True, description="Default Cj."
    )
    waveform: PowerWaveformSpec | None = Field(
        default=None, description="Default waveform."
    )
    joule_waveform: PowerWaveformSpec | None = Field(
        default=None, description="Joule waveform."
    )


class ThermalInterfaceInput(_StrictInputModel):
    """Thermal interface material (TIM) and contact resistance specification."""

    thickness_mm: float = Field(default=0.0, ge=0.0, le=50.0, description="TIM thickness (mm).")
    k_w_per_mk: float = Field(default=3.0, gt=0.0, le=5000.0, description="TIM k (W/mK).")
    contact_resistance_k_per_w: float = Field(
        default=0.0, ge=0.0, le=1000.0, description="Lumped contact R (K/W)."
    )
    contact_resistance_m2k_per_w: float = Field(
        default=0.0, ge=0.0, le=10.0, description="Area contact R (m2K/W)."
    )


class SolidHeatPatchInput(_StrictInputModel):
    """Volumetric heat-injection region inside a 3D solid."""

    name: str = Field(default="patch", min_length=1, description="Patch name.")
    box_mm: list[float] = Field(
        min_length=6, max_length=6, description="[x0, y0, z0, x1, y1, z1] (mm)."
    )
    power_w: float = Field(ge=0.0, le=100000.0, description="Patch heat (W).")

    @model_validator(mode="after")
    def _validate_box(self) -> "SolidHeatPatchInput":
        x0, y0, z0, x1, y1, z1 = self.box_mm
        if x1 <= x0 or y1 <= y0 or z1 <= z0:
            raise ValueError("box_mm must satisfy x1 > x0, y1 > y0, z1 > z0.")
        return self


class SolidMaterialOverrideInput(_StrictInputModel):
    """Thermal material override for a named 3D solid or STEP/OBJ body."""

    name: str | None = Field(default="custom", min_length=1, description="Material name.")
    k_w_per_mk: float = Field(gt=0.0, le=5000.0, description="Isotropic k (W/mK).")
    k_xy_w_per_mk: float | None = Field(
        default=None, gt=0.0, le=5000.0, description="In-plane k_xy (W/mK)."
    )
    k_z_w_per_mk: float | None = Field(
        default=None, gt=0.0, le=5000.0, description="Through-plane k_z (W/mK)."
    )
    rho_cp_j_per_m3k: float = Field(
        default=2.4e6, gt=0.0, le=1.0e8, description="Volumetric heat capacity (J/m3K)."
    )
    emissivity: float = Field(default=0.85, ge=0.0, le=1.0, description="Emissivity.")
    is_die: bool = Field(default=False, description="Mark solid as active die.")


class ThermalSolid3DInput(_StrictInputModel):
    """Explicit 3D thermal solid specification (heatsink, spreader, shield, enclosure wall)."""

    name: str = Field(min_length=1, description="Unique 3D solid name.")
    box_mm: list[float] = Field(
        min_length=6, max_length=6, description="[x0, y0, z0, x1, y1, z1] (mm)."
    )
    k_w_per_mk: float = Field(default=205.0, gt=0.0, le=5000.0, description="Isotropic k (W/mK).")
    k_xy_w_per_mk: float | None = Field(
        default=None, gt=0.0, le=5000.0, description="In-plane k_xy (W/mK)."
    )
    k_z_w_per_mk: float | None = Field(
        default=None, gt=0.0, le=5000.0, description="Through-plane k_z (W/mK)."
    )
    rho_cp_j_per_m3k: float = Field(
        default=2.43e6, gt=0.0, le=1.0e8, description="Volumetric heat capacity (J/m3K)."
    )
    emissivity: float = Field(default=0.85, ge=0.0, le=1.0, description="Emissivity.")
    voxel_size_mm: float | list[float] | None = Field(
        default=None, description="Voxel size (mm) or [dx, dy, dz] (mm)."
    )
    amr_levels: int = Field(default=0, ge=0, le=2, description="2-to-1 AMR refinement levels.")
    max_voxels: int | None = Field(default=None, ge=1, le=50000, description="Per-solid DOF cap.")
    attach_layer: str | None = Field(default=None, description="Target PCB layer name.")
    attach_junctions: list[str] = Field(
        default_factory=list, description="Attached 2R junction refdes list."
    )
    interface: ThermalInterfaceInput | None = Field(default=None, description="Contact TIM spec.")
    h_conv_w_per_m2k: float | None = Field(
        default=None, ge=0.0, le=5000.0, description="Explicit surface h_conv (W/m2K)."
    )
    adiabatic_faces: list[Literal["x_min", "x_max", "y_min", "y_max", "z_min", "z_max"]] = Field(
        default_factory=list, description="Insulated faces."
    )
    fixed_temp_faces: dict[Literal["x_min", "x_max", "y_min", "y_max", "z_min", "z_max"], float] = (
        Field(default_factory=dict, description="Fixed-temperature faces (C).")
    )
    heat_patches: list[SolidHeatPatchInput] = Field(
        default_factory=list, description="Internal volumetric heat patches."
    )
    contact_tol_mm: float = Field(default=0.25, ge=0.0, le=10.0, description="Contact tol (mm).")

    @model_validator(mode="after")
    def _validate_solid(self) -> "ThermalSolid3DInput":
        x0, y0, z0, x1, y1, z1 = self.box_mm
        if x1 <= x0 or y1 <= y0 or z1 <= z0:
            raise ValueError("box_mm must satisfy x1 > x0, y1 > y0, z1 > z0.")
        if self.voxel_size_mm is not None:
            if isinstance(self.voxel_size_mm, list):
                if len(self.voxel_size_mm) != 3 or any(v <= 0.0 for v in self.voxel_size_mm):
                    raise ValueError("voxel_size_mm list must have 3 positive numbers.")
            elif self.voxel_size_mm <= 0.0:
                raise ValueError("voxel_size_mm must be positive.")
        for face, temp_c in self.fixed_temp_faces.items():
            if temp_c < -270.0 or temp_c > 1000.0:
                raise ValueError(f"fixed_temp_faces[{face!r}] must be in [-270, 1000] C.")
        return self


class AirGapInput(_StrictInputModel):
    """Stagnant-air gap coupling between two 3D solids or a 3D solid and board_top/board_bottom."""

    solid_a: str = Field(min_length=1, description="First solid name, 'board_top', or 'board_bottom'.")
    solid_b: str = Field(min_length=1, description="Second solid name, 'board_top', or 'board_bottom'.")
    max_gap_mm: float = Field(default=5.0, gt=0.0, le=100.0, description="Max gap (mm).")
    k_air_w_per_mk: float = Field(default=0.0262, gt=0.0, le=5.0, description="Air k (W/mK).")
    emissivity_a: float = Field(default=0.85, ge=0.0, le=1.0, description="Surface A emissivity.")
    emissivity_b: float = Field(default=0.85, ge=0.0, le=1.0, description="Surface B emissivity.")
    include_radiation: bool = Field(default=True, description="Include gap radiation.")

    @model_validator(mode="after")
    def _validate_gap(self) -> "AirGapInput":
        if self.solid_a == self.solid_b:
            raise ValueError("AirGapInput solid_a and solid_b must be distinct.")
        return self



class InterconnectConfigInput(_StrictInputModel):
    """Strict validated overrides matching `InterconnectConfig` for multi-node interconnect modeling."""

    solder_k_w_per_mk: float | None = Field(
        default=None, gt=0.0, le=1000.0, description="Solder thermal conductivity (W/m·K)."
    )
    solder_standoff_mm: float | None = Field(
        default=None, gt=0.0, le=10.0, description="Solder joint standoff height (mm)."
    )
    stencil_coverage: float | None = Field(
        default=None, gt=0.0, le=1.0, description="Solder paste stencil coverage fraction (0..1]."
    )
    void_fraction: float | None = Field(
        default=None, ge=0.0, le=1.0, description="Solder void area fraction [0..1]."
    )
    via_wick_fraction: float | None = Field(
        default=None, ge=0.0, le=1.0, description="Uncapped EPAD via solder wicking fraction [0..1]."
    )
    min_effective_solder_fraction: float | None = Field(
        default=None, gt=0.0, le=1.0, description="Minimum effective solder area fraction floor."
    )
    leadframe_alloy: Literal["copper", "alloy42"] | None = Field(
        default=None, description="Leadframe alloy ('copper' or 'alloy42')."
    )
    leadframe_k_w_per_mk: float | None = Field(
        default=None, gt=0.0, le=1000.0, description="Custom leadframe conductivity (W/m·K)."
    )
    lead_style: Literal["auto", "gull_wing", "j_lead", "qfn"] | None = Field(
        default=None, description="Package lead geometry style."
    )
    lead_length_mm: float | None = Field(
        default=None, gt=0.0, le=50.0, description="Effective lead length (mm)."
    )
    lead_width_mm: float | None = Field(
        default=None, gt=0.0, le=50.0, description="Effective lead width (mm)."
    )
    lead_thickness_mm: float | None = Field(
        default=None, gt=0.0, le=10.0, description="Effective lead thickness (mm)."
    )
    solder_fillet_rth_c_per_w: float | None = Field(
        default=None, gt=0.0, le=10000.0, description="Per-pin solder fillet resistance (C/W)."
    )
    bga_ball_height_mm: float | None = Field(
        default=None, gt=0.0, le=10.0, description="BGA collapsed ball height (mm)."
    )
    bga_pad_radius_mm: float | None = Field(
        default=None, gt=0.0, le=10.0, description="BGA pad radius (mm)."
    )
    bga_mid_radius_mm: float | None = Field(
        default=None, gt=0.0, le=10.0, description="BGA ball mid-plane radius (mm)."
    )
    bga_die_shadow_ratio: float | None = Field(
        default=None, gt=0.0, le=1.0, description="BGA die-shadow inner ball ratio (0..1]."
    )
    bga_substrate_r_spread_c_per_w: float | None = Field(
        default=None, ge=0.0, le=10000.0, description="BGA package substrate spreading Rth (C/W)."
    )
    r_epad_branch_c_per_w: float | None = Field(
        default=None, gt=0.0, le=1.0e12, description="Explicit EPAD branch resistance override (C/W)."
    )
    r_lead_per_pin_c_per_w: float | None = Field(
        default=None, gt=0.0, le=1.0e12, description="Explicit per-lead resistance override (C/W)."
    )
    r_j_to_leads_internal_c_per_w: float | None = Field(
        default=None, gt=0.0, le=1.0e12, description="Explicit junction-to-leads internal Rth (C/W)."
    )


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
    theta_jc_bottom_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Rjc bottom (C/W)."
    )
    psi_jt_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Psi_JT (C/W)."
    )
    psi_jb_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Psi_JB (C/W)."
    )
    interconnect_mode: Literal["auto", "legacy_2r"] | None = Field(
        default=None, description="Interconnect network mode ('auto' or 'legacy_2r')."
    )
    interconnect: InterconnectConfigInput | None = Field(
        default=None, description="Multi-node solder, leadframe, and BGA interconnect overrides."
    )
    heatsink_rth_c_per_w: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Heatsink Rth (C/W)."
    )
    heatsink_fin_height_mm: float | None = Field(
        default=None, gt=0.0, le=200.0, description="Parametric 3D heatsink fin height (mm)."
    )
    heatsink_fin_density_per_cm: float | None = Field(
        default=None, gt=0.0, le=50.0, description="Parametric 3D heatsink fin density (/cm)."
    )
    heatsink_conductivity_w_per_mk: float | None = Field(
        default=None, gt=0.0, le=5000.0, description="Parametric 3D heatsink k (W/mK)."
    )
    heatsink_base_thickness_mm: float | None = Field(
        default=None, gt=0.0, le=50.0, description="Parametric 3D heatsink base thickness (mm)."
    )
    heatsink_fin_thickness_mm: float | None = Field(
        default=None, gt=0.0, le=20.0, description="Parametric 3D heatsink fin thickness (mm)."
    )
    heatsink_footprint_mm: list[float] | None = Field(
        default=None, min_length=2, max_length=2, description="Parametric 3D heatsink [w, h] (mm)."
    )
    heatsink_h_conv_w_per_m2k: float | None = Field(
        default=None, ge=0.0, le=5000.0, description="Parametric 3D heatsink h_conv (W/m2K)."
    )
    heatsink_rho_cp_j_per_m3k: float | None = Field(
        default=None, gt=0.0, le=1.0e8, description="Parametric 3D heatsink rho*cp (J/m3K)."
    )
    tj_max_c: float | None = Field(
        default=None, ge=0.001, le=10000.0, description="Max Tj (C)."
    )
    pad_heat_only: bool = Field(default=False, description="Pad heat only.")
    use_package_model: bool = Field(default=False, description="Use a documented 2R model.")
    thermal_model_source: str | None = Field(
        default=None, max_length=512, description="Model source."
    )
    waveform: PowerWaveformSpec | None = Field(
        default=None, description="Per-device transient power waveform."
    )
    junction_capacitance_j_per_k: float | None = Field(
        default=None, ge=0.0, le=1000.0, description="Junction thermal capacitance (J/K)."
    )


class Solid3DTimInput(_StrictInputModel):
    """Thermal interface material (TIM) between 3D solids and the PCB."""

    thickness_mm: float = Field(default=0.0, ge=0.0, le=50.0, description="TIM thickness (mm).")
    k_w_per_mk: float = Field(
        default=3.0, gt=0.0, le=500.0, description="TIM thermal conductivity (W/m·K)."
    )
    contact_resistance_k_per_w: float = Field(
        default=0.0, ge=0.0, le=1000.0, description="Lumped contact resistance (K/W)."
    )
    contact_resistance_m2k_per_w: float = Field(
        default=0.0, ge=0.0, le=10.0, description="Specific contact resistance (m^2·K/W)."
    )


class ThermalSolveOptions(_StrictInputModel):
    """Typed thermal solve options shared between CLI (`--config`) and MCP requests."""

    mode: Literal["steady", "transient"] = Field(
        default="steady", description="Thermal solve mode ('steady' or 'transient')."
    )
    transient: ThermalTransientOptions | None = Field(
        default=None, description="Transient solve options when mode='transient'."
    )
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
    solids_3d: list[ThermalSolid3DInput] | None = Field(
        default=None, description="Explicit 3D thermal solids (heatsinks, spreaders, shields)."
    )
    air_gaps: list[AirGapInput] | None = Field(
        default=None,
        description="Stagnant-air gaps between 3D solids or a 3D solid and board_top/board_bottom.",
    )
    step_path: str | None = Field(
        default=None,
        min_length=1,
        description="Board/assembly 3D STEP file path for 3D solid conduction.",
        json_schema_extra=path_extra(),
    )
    obj_path: str | None = Field(
        default=None,
        min_length=1,
        description="Board/assembly Wavefront OBJ file path for 3D solid conduction.",
        json_schema_extra=path_extra(),
    )
    discover_kicad_models: bool = Field(
        default=False,
        description="Discover, transform, and couple KiCad footprint (model ...) STEP/OBJ files.",
    )
    kicad_3dmodel_dirs: list[str] | None = Field(
        default=None,
        description="Additional search directories for KiCad footprint 3D model files.",
        json_schema_extra=path_extra(PATH_KIND_PATH_LIST),
    )
    solid_3d_material_overrides: dict[str, str | SolidMaterialOverrideInput] | None = Field(
        default=None,
        description="Per-solid material preset name or custom thermal properties.",
    )
    solid_3d_tim: ThermalInterfaceInput | None = Field(
        default=None,
        description="Thermal interface material (TIM) between 3D solids and the PCB.",
    )
    max_solid_voxels: int = Field(
        default=25000, ge=1, le=200000, description="Global 3D voxel DOF budget.",
    )


__all__ = [
    "AirGapInput",
    "ChassisContactInput",
    "InterconnectConfigInput",
    "PowerWaveformSpec",
    "Solid3DTimInput",
    "SolidHeatPatchInput",
    "SolidMaterialOverrideInput",
    "ThermalEdgeClampInput",
    "ThermalInterfaceInput",
    "ThermalSolid3DInput",
    "ThermalSolveOptions",
    "ThermalTransientOptions",
    "ThermalTrialDeviceSpec",
]

"""Stage identifiers, display labels and rule descriptions shared by the CI runner."""

from __future__ import annotations

CI_REPORT_SCHEMA_VERSION: str = "eprjphys/ci-report/v1"


PR_COMMENT_MARKER: str = "<!-- eprjphys-ci-report -->"


SARIF_SCHEMA_URL: str = "https://json.schemastore.org/sarif-2.1.0.json"


STAGE_IDS: dict[str, str] = {
    "integrity": "S0:integrity",
    "bom_netlist": "S1:bom_netlist",
    "semantic_diff": "S2:semantic_diff",
    "physics": "S3:physics",
    "constraints": "S4:constraints",
    "netcheck": "S6:netcheck",
    "native_drc": "S5:native_drc",
}


STAGE_LABELS_ZH: dict[str, str] = {
    "integrity": "版图完整性",
    "bom_netlist": "BOM 与网表",
    "semantic_diff": "语义变更分析",
    "physics": "多物理场分析",
    "constraints": "项目规则校验",
    "netcheck": "原理图到 PCB 网络一致性",
    "native_drc": "原生 DRC",
}


TARGET_LABELS_ZH: dict[str, str] = {
    "tapeout-signoff": "投板终审",
    "physics-full": "物理检查",
    "pr-fast": "快速检查",
}


def format_target_label_zh(target: str) -> str:
    """Map machine signoff target IDs to plain Chinese display labels."""
    key = str(target or "").strip().lower()
    return TARGET_LABELS_ZH.get(key, str(target or ""))


#: Stages whose skipping fails sign-off unless `gates.required_stages` overrides it.
#: S5 native DRC is optional because the lceda-pro CLI is often absent in headless CI.
DEFAULT_REQUIRED_STAGES: tuple[str, ...] = (
    "integrity",
    "bom_netlist",
    "netcheck",
    "semantic_diff",
    "physics",
    "constraints",
)


SIGNOFF_LEVELS: tuple[str, ...] = ("full", "conditional", "waived", "warn", "fail", "error")


SIGNOFF_BLOCKING_POLICY: str = "severity>=error"

PARSE_FAILED_NOTE: str = "Skipped because board integrity parse failed."


_RULE_DESCRIPTIONS: dict[str, str] = {
    "GATE_MAX_LAYOUT_FINDINGS": "Unwaived layout findings exceed the review budget.",
    "CI_CONFIG_ERROR": "Invalid CI configuration, manifest schema, target, or missing board path.",
    "INTEGRITY_SOURCE_MUTATED": "Source board SHA-256 changed during read-only CI execution.",
    "INTEGRITY_PARSE_ERROR": "Board file failed deterministic parsing.",
    "INTEGRITY_PARSE_WARNING": "Board parser emitted non-fatal warnings.",
    "BOM_DUPLICATE_REFDES": "Multiple components share the same reference designator.",
    "BOM_REQUIRED_FIELD": "Component is missing a required BOM field.",
    "BOM_DISALLOWED_DNP_NET": "A DNP component is attached to a protected non-DNP net.",
    "GATE_MAX_CRITICAL_ECN": "Semantic diff exceeded allowed Critical ECN count.",
    "GATE_MAX_HIGH_ECN": "Semantic diff exceeded allowed High ECN count.",
    "GATE_MAX_IR_DROP_MV": "Power rail IR-drop exceeded absolute mV budget.",
    "GATE_IR_DROP_REGRESSION_MV": "Power rail IR-drop regressed beyond mV tolerance vs base.",
    "GATE_IR_DROP_REGRESSION_PCT": "Power rail IR-drop regressed beyond percentage tolerance.",
    "GATE_RETURN_SPLIT_INCREASE": "High-speed return-path split crossings increased vs base.",
    "GATE_MAX_IMPEDANCE_VIOLATIONS": "Impedance scan violations exceeded configured budget.",
    "SI_DIFF_WIDTH_UNIFORMITY": (
        "Differential pair trace width deviates from same-layer trunk nominal width."
    ),
    "SI_DIFF_GAP_UNIFORMITY": (
        "Differential pair coupling gap widens excessively over a sustained span."
    ),
    "SI_DIFF_ASYMMETRIC_FANOUT": (
        "Differential pair pad exit/entry is off-center or uses asymmetric "
        "one-sided diagonal gathering."
    ),
    "SI_MEANDER_GEOMETRY": (
        "Meander or high-speed routing violates width, self-coupling spacing, or corner geometry."
    ),
    "SI_XTAL_PROXIMITY": (
        "Sensitive, high-speed, or analog copper/pin violates crystal 1.5 mm keepout zone."
    ),
    "SI_XTAL_BODY_KEEPOUT": (
        "Crystal body projection contains internal vias, copper intrusion, "
        "or lacks top/underneath pour keepouts."
    ),
    "SI_ESD_BYPASS_TRACE": (
        "Flow-through ESD/TVS same-net input/output pins are illegally bridged by PCB copper."
    ),
    "SI_PWR_THIN_FEED": (
        "Power/supply trace is narrower than 0.30 mm over >1.2 mm instead of "
        "using a wide strap or via transition."
    ),
    "SI_TRACE_RIGHT_OR_ACUTE_ANGLE": (
        "Same-layer trace corner forms a 90-degree right angle or acute angle."
    ),
    "SI_SAME_NET_REDUNDANT_LOOP": (
        "Net has redundant overlapping/parallel trace paths, local closed self-loops, "
        "or dangling T-stubs."
    ),
    "SI_PAD_BLOAT_WITHOUT_TAPER": (
        "Widened trace overhangs or lands off-center on a smaller SMD pad "
        "without teardrop/pour taper."
    ),
    "SI_RETURN_GROUND_CROWDING": (
        "High-speed or meander trace hugs neighboring foreign pads so closely "
        "that coplanar return ground is pinched."
    ),
    "SI_HS_PATH_XTALK": (
        "High-speed data paths or distinct differential pairs violate 3W/3S separation "
        "or crosstalk threshold."
    ),
    "GATE_MAX_TEMP_RISE_C": "Power rail peak temperature rise exceeded thermal budget.",
    "CONSTRAINT_BOARD_SIZE_WIDTH": "Board width exceeds maximum allowed outline envelope.",
    "CONSTRAINT_BOARD_SIZE_HEIGHT": "Board height exceeds maximum allowed outline envelope.",
    "CONSTRAINT_EDGE_CLEARANCE": "Board feature violates minimum edge clearance to outline.",
    "CONSTRAINT_MIN_TRACE_WIDTH": "Copper trace width is below configured minimum.",
    "CONSTRAINT_MIN_VIA_COUNT": "Net has fewer vias than required minimum.",
    "CONSTRAINT_KEEPOUT_OVERLAP": "Copper feature overlaps a forbidden keepout region.",
    "CONSTRAINT_REQUIRED_BOM_FIELD": "Component is missing a required BOM field.",
    "CONSTRAINT_DISALLOWED_DNP_NET": "A DNP component is attached to a disallowed net.",
    "WAIVER_EXPIRED": "A manifest waiver has passed its expiration date.",
    "NATIVE_DRC_VIOLATION": "Native lceda-pro DRC reported a design rule violation.",
}

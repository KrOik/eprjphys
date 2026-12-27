import re
from collections.abc import Mapping
from typing import Any

_DISPLAY_ID_RE = re.compile(
    r"(?:[a-fA-F0-9]{16}|[a-fA-F0-9]{32}|[a-fA-F0-9]{64}|"
    r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})(?:\.\d+)?"
)
_HEX_ID_RE = re.compile(r"(?i)([a-f\d]{16}){1,2}")
_SKIP_VALUES: frozenset[str] = frozenset({"-", "--", "N/A"})

_DEVICE_ATTR_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "model",
        (
            "Model",
            "Manufacturer Part",
            "Manufacturer Part Number",
            "MPN",
            "型号",
            "制造商料号",
        ),
    ),
    ("manufacturer", ("Manufacturer", "Brand", "品牌", "制造商")),
    (
        "supplier_part",
        (
            "Supplier Part",
            "LCSC Part",
            "LCSC Part Number",
            "LCSC",
            "LCSC Part #",
            "LCSC ID",
            "立创编号",
            "商品编号",
            "立创商城编号",
        ),
    ),
    ("part_name", ("Part Name", "LCSC Part Name", "Product Name", "商品名称", "商品名", "品名")),
    ("category", ("Category", "LCSC Category", "分类", "类目", "器件类型", "Function")),
    ("description", ("Description", "描述")),
    ("package", ("Supplier Footprint", "Package", "封装")),
    ("value", ("Value", "参数值")),
    (
        "rated_voltage",
        (
            "Voltage Rating",
            "Rated Voltage",
            "Rated Voltage V",
            "Voltage",
            "额定电压",
            "耐压",
        ),
    ),
    (
        "dielectric",
        (
            "Dielectric",
            "Temperature Coefficient",
            "温度系数",
            "介质",
            "材质(温度系数)",
        ),
    ),
    ("tolerance", ("Tolerance", "精度", "容差", "误差")),
    ("capacitance", ("Capacitance", "容值", "电容量")),
    ("resistance", ("Resistance", "阻值", "电阻值")),
    ("inductance", ("Inductance", "感值", "电感值")),
    ("esr", ("ESR", "ESR Ohm", "等效串联电阻")),
    ("esl", ("ESL", "ESL H", "等效串联电感")),
    ("dcr", ("DCR", "DCR Ohm", "直流电阻")),
    ("rds_on", ("Rds(on)", "RDS ON", "RDS ON Ohm", "导通电阻")),
    # An explicit operating point is distinct from a package rating,
    # maximum current, nameplate power or a copper-path test.
    (
        "dissipation_w",
        (
            "Dissipation W",
            "Actual Dissipation W",
            "Operating Dissipation W",
            "实际耗散功率",
            "实际功耗",
            "工作功耗",
        ),
    ),
    ("operating_voltage_v", ("Operating Voltage V", "Actual Voltage V", "实际工作电压")),
    (
        "operating_output_current_a",
        (
            "Operating Output Current A",
            "Actual Output Current A",
            "实际输出电流",
            "实际负载电流",
        ),
    ),
    ("input_voltage", ("Input Voltage", "Input Voltage V", "输入电压")),
    ("output_voltage", ("Output Voltage V", "Output Voltage", "Vout", "输出电压")),
    (
        "feedback_voltage",
        (
            "Feedback Voltage V",
            "Feedback Voltage",
            "VFB",
            "反馈电压",
            "基准电压",
        ),
    ),
    ("switching_frequency", ("Switching Frequency Hz", "Switching Frequency", "开关频率")),
    ("efficiency", ("Efficiency Pct", "Efficiency", "效率")),
    (
        "operating_current_a",
        (
            "Operating Current A",
            "Operating Current",
            "Actual Current A",
            "Actual Current",
            "实际工作电流",
            "工作电流",
        ),
    ),
    ("supply_current", ("Supply Current A", "Supply Current", "供电电流")),
    ("quiescent_current", ("Quiescent Current A", "Quiescent Current", "Iq", "静态电流")),
    ("load_step", ("Load Step A", "Load Step", "Step Current", "阶跃电流")),
)

_NORMALIZED_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (key, tuple(name.replace(" ", "").lower() for name in names))
    for key, names in _DEVICE_ATTR_ALIASES
)
_NORMALIZED_ALIAS_TO_KEY: dict[str, str] = {
    norm_name: key for key, norm_names in _NORMALIZED_ALIASES for norm_name in norm_names
}
_KEY_STRIP_TRANS = str.maketrans("", "", " _")


def display_field(*values: str | None) -> str:
    """Prefer a readable value over an EDA expression, object UUID or library digest."""
    for v in values:
        if v and not v.startswith(("=", "{")) and not _DISPLAY_ID_RE.fullmatch(v):
            return v
    return ""


def device_attributes(attrs: Mapping[str, Any]) -> dict[str, str]:
    """Keep product identity, never arbitrary custom fields or links from a project."""
    if not attrs:
        return {}
    alias_to_key = _NORMALIZED_ALIAS_TO_KEY
    trans = _KEY_STRIP_TRANS
    normalized: dict[str, Any] = {}
    matched_keys: set[str] = set()
    for k, v in attrs.items():
        nk = (k if type(k) is str else str(k)).translate(trans).lower()
        target = alias_to_key.get(nk)
        if target is not None:
            normalized[nk] = v
            matched_keys.add(target)
    if not matched_keys:
        return {}

    result: dict[str, str] = {}
    hex_fullmatch = _HEX_ID_RE.fullmatch
    skip_vals = _SKIP_VALUES
    for key, norm_names in _NORMALIZED_ALIASES:
        if key not in matched_keys:
            continue
        for norm_name in norm_names:
            raw = normalized.get(norm_name)
            if raw is None:
                continue
            if isinstance(raw, (float, int)) and not isinstance(raw, bool):
                raw = str(raw)
            if not isinstance(raw, str):
                continue
            text = " ".join(raw.split())
            if (
                not text
                or text in skip_vals
                or text.startswith(("=", "{"))
                or "://" in text
                or hex_fullmatch(text)
            ):
                continue
            result[key] = text[:512]
            break
    return result

import re
from collections.abc import Mapping
from typing import Any


def display_field(*values: str | None) -> str:
    """Prefer a readable value over an EDA expression, object UUID or library digest."""
    return next(
        (
            v for v in values if v and not v.startswith(("=", "{"))
            and not re.fullmatch(
                r"(?:[a-fA-F0-9]{16}|[a-fA-F0-9]{32}|[a-fA-F0-9]{64}|"
                r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})(?:\.\d+)?", v
            )
        ),
        "",
    )


def device_attributes(attrs: Mapping[str, Any]) -> dict[str, str]:
    """Keep product identity, never arbitrary custom fields or links from a project."""
    aliases = {
        "model": (
            "Model",
            "Manufacturer Part",
            "Manufacturer Part Number",
            "MPN",
            "型号",
            "制造商料号",
        ),
        "manufacturer": ("Manufacturer", "Brand", "品牌", "制造商"),
        "supplier_part": (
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
        "part_name": ("Part Name", "LCSC Part Name", "Product Name", "商品名称", "商品名", "品名"),
        "category": ("Category", "LCSC Category", "分类", "类目", "器件类型", "Function"),
        "description": ("Description", "描述"),
        "package": ("Supplier Footprint", "Package", "封装"),
        "value": ("Value", "参数值"),
        "rated_voltage": (
            "Voltage Rating",
            "Rated Voltage",
            "Rated Voltage V",
            "Voltage",
            "额定电压",
            "耐压",
        ),
        "dielectric": (
            "Dielectric",
            "Temperature Coefficient",
            "温度系数",
            "介质",
            "材质(温度系数)",
        ),
        "tolerance": ("Tolerance", "精度", "容差", "误差"),
        "capacitance": ("Capacitance", "容值", "电容量"),
        "resistance": ("Resistance", "阻值", "电阻值"),
        "inductance": ("Inductance", "感值", "电感值"),
        "esr": ("ESR", "ESR Ohm", "等效串联电阻"),
        "esl": ("ESL", "ESL H", "等效串联电感"),
        "dcr": ("DCR", "DCR Ohm", "直流电阻"),
        "input_voltage": ("Input Voltage", "Input Voltage V", "输入电压"),
        "output_voltage": ("Output Voltage V", "Output Voltage", "Vout", "输出电压"),
        "feedback_voltage": (
            "Feedback Voltage V",
            "Feedback Voltage",
            "VFB",
            "反馈电压",
            "基准电压",
        ),
        "switching_frequency": ("Switching Frequency Hz", "Switching Frequency", "开关频率"),
        "efficiency": ("Efficiency Pct", "Efficiency", "效率"),
        "supply_current": (
            "Supply Current A",
            "Supply Current",
            "Operating Current",
            "工作电流",
            "供电电流",
        ),
        "quiescent_current": ("Quiescent Current A", "Quiescent Current", "Iq", "静态电流"),
        "load_step": ("Load Step A", "Load Step", "Step Current", "阶跃电流"),
    }
    normalized = {str(k).replace(" ", "").replace("_", "").lower(): v for k, v in attrs.items()}
    result = {}
    for key, names in aliases.items():
        for name in names:
            raw = normalized.get(name.replace(" ", "").lower())
            if isinstance(raw, (float, int)) and not isinstance(raw, bool):
                raw = str(raw)
            if not isinstance(raw, str):
                continue
            text = " ".join(raw.split())
            if (
                not text
                or text in {"-", "--", "N/A"}
                or text.startswith(("=", "{"))
                or "://" in text
                or re.fullmatch(r"(?i)([a-f\d]{16}){1,2}", text)
            ):
                continue
            result[key] = text[:512]
            break
    return result

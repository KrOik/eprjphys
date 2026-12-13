import re
from collections.abc import Mapping
from typing import Any


def _device_attributes(attrs: Mapping[str, Any]) -> dict[str, str]:
    """Keep product identity, never arbitrary custom fields or links from a project."""
    aliases = {
        "model": ("Manufacturer Part", "Manufacturer Part Number", "MPN", "型号", "制造商料号"),
        "manufacturer": ("Manufacturer", "Brand", "品牌", "制造商"),
        "supplier_part": ("Supplier Part", "LCSC Part", "LCSC Part Number", "立创编号", "商品编号"),
        "part_name": ("LCSC Part Name", "Product Name", "商品名称"),
        "category": ("Category", "LCSC Category", "分类", "类目", "器件类型", "Function"),
        "description": ("Description", "描述"),
        "package": ("Supplier Footprint", "Package", "封装"),
        "value": ("Value", "参数值"),
        "rated_voltage": ("Rated Voltage", "Voltage", "额定电压", "耐压"),
        "dielectric": ("Dielectric", "Temperature Coefficient", "温度系数", "介质"),
    }
    normalized = {str(k).replace(" ", "").replace("_", "").lower(): v for k, v in attrs.items()}
    result = {}
    for key, names in aliases.items():
        for name in names:
            raw = normalized.get(name.replace(" ", "").lower())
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

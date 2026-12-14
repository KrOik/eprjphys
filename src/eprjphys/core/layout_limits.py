"""Engineering review triggers, not fabrication rules or universal sign-off limits.

One table is shared by the geometry measurements and the report catalog.
Equality at the threshold is accepted. Lower bounds are especially important:
more connected vias, wider copper and more clearance are not violations.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LayoutLimit:
    value: float
    unit: str = "mm"
    minimum: bool = False

    def tripped(self, measured):
        delta = self.value - measured if self.minimum else measured - self.value
        return delta > 1e-7

    @property
    def label(self):
        return f"建议{'至少' if self.minimum else '不超过'} {self.value:g} {self.unit}"


LAYOUT_LIMITS = {
    "LAY_PROTECTION_STUB": LayoutLimit(1.0),
    "LAY_PROTECTION_ORDER": LayoutLimit(0.5),
    "LAY_PROTECTION_RETURN": LayoutLimit(2.0),
    "LAY_DECOUPLING_MISSING": LayoutLimit(1, "颗", True),
    "LAY_DECOUPLING_OPEN": LayoutLimit(1, "条", True),
    "LAY_DECOUPLING_LENGTH": LayoutLimit(10.0),
    "LAY_DECOUPLING_AREA": LayoutLimit(6.0, "mm²"),
    "LAY_FEEDBACK_LENGTH": LayoutLimit(3.0),
    "LAY_FEEDBACK_CLEARANCE": LayoutLimit(0.5, minimum=True),
    "LAY_SHUNT_SHARED": LayoutLimit(0.2),
    "LAY_THERMAL_VIAS": LayoutLimit(1, "个", True),
    "LAY_POUR_NECK": LayoutLimit(0.3, minimum=True),
    "LAY_PAD_SPOKES": LayoutLimit(0.6, minimum=True),
    "LAY_SENSITIVE_CLEARANCE": LayoutLimit(0.5, minimum=True),
}

"""Single source of plain-Chinese rule metadata for every finding the panel can show.

Every physics finding and every sign-off check carries a stable ``rule_code``. This
catalog maps that code to a short Chinese name, the pass/fail limits actually used by
the graders in :mod:`eprjphys.report.summary`, a one-sentence "why it matters" and a
generic fix hint. Findings fill in measured values and concrete fix steps themselves;
the catalog only supplies what is identical for every occurrence of a rule.

Design goals (see ``docs/design/ui-spec.md`` §15):

* junior engineers and demo judges should understand a finding without knowing the
  internal solver vocabulary;
* thresholds are shown next to the measured value, so the verdict is explainable;
* no English sentence or snake_case code ever reaches user-visible text.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from eprjphys.core.layout_limits import LAYOUT_LIMITS, LayoutLimit
from eprjphys.core.ota_registry import get_ota_domain

# Grading limits. ``summary.py`` imports these so the numbers shown to the user and the
# numbers used to grade can never drift apart.
IR_DROP_WARN_PCT: float = 3.0
IR_DROP_ERROR_PCT: float = 5.0
# Calibrated to IPC-2152 1 oz (35 um) copper with plane thermal coupling:
# ~65 A/mm^2 corresponds to ~10-15 C rise on a 0.5 mm trace; >=120 A/mm^2 is serious heating.
CURRENT_DENSITY_WARN_A_MM2: float = 65.0
CURRENT_DENSITY_ERROR_A_MM2: float = 120.0
TEMP_WARN_C: float = 60.0
TEMP_ERROR_C: float = 85.0
TEMP_RISE_WARN_C: float = 25.0
TEMP_RISE_ERROR_C: float = 45.0
VIA_LOAD_WARN_PCT: float = 80.0
VIA_LOAD_ERROR_PCT: float = 100.0
RETURN_PATH_ERROR_SCORE: float = 5.0
RETURN_PATH_MERGE_RADIUS_MM: float = 3.0
HOTSPOT_MERGE_RADIUS_MM: float = 6.0
GND_NOISE_ANALOG_WARN_MV: float = 10.0
GND_NOISE_ANALOG_ERROR_MV: float = 25.0
GND_NOISE_DIGITAL_WARN_MV: float = 30.0
GND_NOISE_DIGITAL_ERROR_MV: float = 60.0
VIA_TARGET_TEMP_RISE_C: float = 10.0
MIN_THERMAL_VIA_RISE_C: float = 5.0


_THRESHOLD_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "drop_warn_pct": ("drop_warn_pct", "dropWarnPct", "ir_drop_warn_pct"),
    "drop_error_pct": ("drop_error_pct", "dropErrorPct", "ir_drop_error_pct"),
    "j_warn_a_mm2": ("j_warn_a_mm2", "jWarnAMm2", "current_density_warn_a_mm2"),
    "j_error_a_mm2": ("j_error_a_mm2", "jErrorAMm2", "current_density_error_a_mm2"),
    "via_warn_util_pct": ("via_warn_util_pct", "viaWarnUtilPct", "via_load_warn_pct"),
    "via_error_util_pct": ("via_error_util_pct", "viaErrorUtilPct", "via_load_error_pct"),
    "via_target_temp_rise_c": ("via_target_temp_rise_c", "viaTargetTempRiseC"),
    "min_thermal_via_rise_c": ("min_thermal_via_rise_c", "minThermalViaRiseC"),
    "temp_warn_c": ("temp_warn_c", "tempWarnC"),
    "temp_error_c": ("temp_error_c", "tempErrorC"),
    "temp_rise_warn_c": ("temp_rise_warn_c", "tempRiseWarnC"),
    "temp_rise_error_c": ("temp_rise_error_c", "tempRiseErrorC"),
    "return_path_error_score": ("return_path_error_score", "returnPathErrorScore"),
    "return_path_merge_radius_mm": ("return_path_merge_radius_mm", "returnPathMergeRadiusMm"),
    "hotspot_merge_radius_mm": ("hotspot_merge_radius_mm", "hotspotMergeRadiusMm"),
    "gnd_noise_analog_warn_mv": ("gnd_noise_analog_warn_mv", "gndNoiseAnalogWarnMv"),
    "gnd_noise_analog_error_mv": ("gnd_noise_analog_error_mv", "gndNoiseAnalogErrorMv"),
    "gnd_noise_digital_warn_mv": ("gnd_noise_digital_warn_mv", "gndNoiseDigitalWarnMv"),
    "gnd_noise_digital_error_mv": ("gnd_noise_digital_error_mv", "gndNoiseDigitalErrorMv"),
}


@dataclass(frozen=True, slots=True)
class RuleThresholds:
    """Dynamic grading thresholds with backward-compatible defaults."""

    drop_warn_pct: float = IR_DROP_WARN_PCT
    drop_error_pct: float = IR_DROP_ERROR_PCT
    j_warn_a_mm2: float = CURRENT_DENSITY_WARN_A_MM2
    j_error_a_mm2: float = CURRENT_DENSITY_ERROR_A_MM2
    via_warn_util_pct: float = VIA_LOAD_WARN_PCT
    via_error_util_pct: float = VIA_LOAD_ERROR_PCT
    via_target_temp_rise_c: float = VIA_TARGET_TEMP_RISE_C
    min_thermal_via_rise_c: float = MIN_THERMAL_VIA_RISE_C
    temp_warn_c: float = TEMP_WARN_C
    temp_error_c: float = TEMP_ERROR_C
    temp_rise_warn_c: float = TEMP_RISE_WARN_C
    temp_rise_error_c: float = TEMP_RISE_ERROR_C
    return_path_error_score: float = RETURN_PATH_ERROR_SCORE
    return_path_merge_radius_mm: float = RETURN_PATH_MERGE_RADIUS_MM
    hotspot_merge_radius_mm: float = HOTSPOT_MERGE_RADIUS_MM
    gnd_noise_analog_warn_mv: float = GND_NOISE_ANALOG_WARN_MV
    gnd_noise_analog_error_mv: float = GND_NOISE_ANALOG_ERROR_MV
    gnd_noise_digital_warn_mv: float = GND_NOISE_DIGITAL_WARN_MV
    gnd_noise_digital_error_mv: float = GND_NOISE_DIGITAL_ERROR_MV

    @property
    def via_warn_util_ratio(self) -> float:
        return self.via_warn_util_pct / 100.0

    @property
    def via_error_util_ratio(self) -> float:
        return self.via_error_util_pct / 100.0

    @classmethod
    def from_overrides(
        cls,
        mapping: Mapping[str, Any] | RuleThresholds | None = None,
    ) -> RuleThresholds:
        """Build RuleThresholds from OTA defaults plus snake_case/camelCase overrides.

        Tolerates unknown keys and non-numeric forward-compatible override values.
        """
        if isinstance(mapping, cls):
            return mapping
        kwargs: dict[str, float] = {}
        ota_thresholds = get_ota_domain("numeric_rules").get("rule_thresholds")
        for layer in (ota_thresholds, mapping):
            if not isinstance(layer, Mapping):
                continue
            for field_name, aliases in _THRESHOLD_KEY_ALIASES.items():
                for alias in aliases:
                    if alias in layer and layer[alias] is not None:
                        raw = layer[alias]
                        if isinstance(raw, bool):
                            continue
                        try:
                            val = float(raw)
                        except (TypeError, ValueError):
                            continue
                        if math.isfinite(val) and val > 0.0:
                            kwargs[field_name] = val
                        break
        return cls(**kwargs)

    def to_dict(self) -> dict[str, float]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class RuleInfo:
    """Static, user-facing description of one rule."""

    code: str
    name: str
    group: str  # "物理" | "信号" | "签核"
    unit: str = ""
    warn_limit: float | None = None
    error_limit: float | None = None
    limit_text: str = ""
    why: str = ""
    fix_hint: str = ""
    aliases: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["aliases"] = list(self.aliases)
        return out


_PHYSICS_RULES: tuple[RuleInfo, ...] = (
    RuleInfo(
        code="PHY_IR_DROP",
        name="电源压降",
        group="物理",
        unit="%",
        warn_limit=IR_DROP_WARN_PCT,
        error_limit=IR_DROP_ERROR_PCT,
        limit_text=(
            f"压降占电源电压 ≥{IR_DROP_ERROR_PCT:g}% 为严重，"
            f"{IR_DROP_WARN_PCT:g}%–{IR_DROP_ERROR_PCT:g}% 为警告"
        ),
        why="走线或铜皮越窄、越长，电阻越大；满载时用电芯片拿到的电压会低于它的最低工作电压，导致复位、死机或性能下降。",
        fix_hint="加宽这段电源走线或改用铺铜连接；空间不够时在旁边并联过孔连到另一层的电源铜皮。",
    ),
    RuleInfo(
        code="PHY_CURRENT_DENSITY",
        name="电流密度",
        group="物理",
        unit="A/mm²",
        warn_limit=CURRENT_DENSITY_WARN_A_MM2,
        error_limit=CURRENT_DENSITY_ERROR_A_MM2,
        limit_text=(
            f"≥{CURRENT_DENSITY_ERROR_A_MM2:g} A/mm² 为严重，"
            f"{CURRENT_DENSITY_WARN_A_MM2:g}–{CURRENT_DENSITY_ERROR_A_MM2:g} A/mm² 为警告"
        ),
        why="同样的电流挤过更窄的铜，单位面积电流越大，发热越集中，长期工作可能烧蚀或起泡。",
        fix_hint="加宽瓶颈处走线，或把 1 oz 铜厚提高到 2 oz。",
    ),
    RuleInfo(
        code="PHY_VIA_LOAD",
        name="过孔载流",
        group="物理",
        unit="%",
        warn_limit=VIA_LOAD_WARN_PCT,
        error_limit=VIA_LOAD_ERROR_PCT,
        limit_text=(
            f"超过单孔安全电流（负载率 ≥{VIA_LOAD_ERROR_PCT:g}%）为严重，"
            f"≥{VIA_LOAD_WARN_PCT:g}% 为警告"
        ),
        why="一个过孔的孔壁铜很薄，能安全通过的电流有限；超载会让孔壁过热，严重时开路。",
        fix_hint="在旁边同一网络的铜皮上并联同规格过孔，把电流分担开。",
    ),
    RuleInfo(
        code="PHY_TEMP",
        name="温升",
        group="物理",
        unit="°C",
        warn_limit=TEMP_WARN_C,
        error_limit=TEMP_ERROR_C,
        limit_text=(
            f"最高温度 ≥{TEMP_ERROR_C:g} °C 或温升 ≥{TEMP_RISE_ERROR_C:g} K 为严重，"
            f"≥{TEMP_WARN_C:g} °C 或温升 ≥{TEMP_RISE_WARN_C:g} K 为警告"
        ),
        why="铜越热电阻越大，电阻越大又越热；温度过高会加速器件老化，严重时形成恶性循环。",
        fix_hint="扩大发热区域的铺铜面积，并加散热过孔把热量导到其他铜层。",
    ),
    RuleInfo(
        code="SI_SPLIT_CROSSING",
        name="高速线跨分割",
        group="信号",
        unit="mm",
        limit_text="高速线下方的参考地平面不能有缝隙",
        why="高速信号的回流电流紧贴在走线正下方的地平面上流动；遇到缝隙只能绕路，会产生振铃和电磁辐射。",
        fix_hint="让走线避开地平面缝隙。",
        aliases=("split_crossing",),
    ),
    RuleInfo(
        code="SI_ANTIPAD_VOID",
        name="高速线经过过孔挖空区",
        group="信号",
        unit="mm",
        limit_text="高速线下方的参考平面应完整，不被过孔挖空区打断",
        why="密集过孔会在地平面上挖出一片空洞，走线经过时阻抗突变，信号质量变差。",
        fix_hint="让走线绕开过孔密集区。",
        aliases=("antipad_void",),
    ),
    RuleInfo(
        code="SI_MISSING_STITCH",
        name="换层缺回流地孔",
        group="信号",
        limit_text="换层回流路径 ≤ 2.5 mm",
        why="信号换层时回流电流也要换层；附近没有地过孔，回流只能绕远路，容易串扰和辐射超标。",
        fix_hint="检查换层处参考地的连通性。",
        aliases=("layer_transition",),
    ),
    RuleInfo(
        code="SI_Z0_DEVIATION",
        name="单端阻抗偏差",
        group="信号",
        unit="Ω",
        limit_text="与目标阻抗偏差不超过 ±10%",
        why="阻抗不匹配会让信号在线上来回反射，造成过冲、振铃和误码。",
        fix_hint="按建议线宽调整走线宽度，或调整到参考平面的介质厚度。",
    ),
    RuleInfo(
        code="SI_Z0_STEP",
        name="阻抗突变",
        group="信号",
        unit="Ω",
        limit_text="同一根线上的阻抗跳变不超过目标值的 10%",
        why="走线中途变宽变窄或换层，会在变化处产生反射。",
        fix_hint="同一根高速线尽量保持线宽一致，换层时两层的线宽按各自叠层分别设定。",
    ),
    RuleInfo(
        code="SI_DIFF_IMPEDANCE",
        name="差分阻抗偏差",
        group="信号",
        unit="Ω",
        limit_text="与目标差分阻抗偏差不超过 ±10%",
        why="差分阻抗不对会造成反射，USB、以太网等接口可能握手失败或误码。",
        fix_hint="按建议调整差分线宽或线距。",
    ),
    RuleInfo(
        code="SI_DIFF_SKEW",
        name="差分线等长",
        group="信号",
        unit="ps",
        limit_text="正负两根线的延时差不超过 15 ps",
        why="两根线不等长时信号到达有先后，差分信号会变成共模噪声。",
        fix_hint="在较短的那根线上加蛇形绕线补齐长度。",
    ),
    RuleInfo(
        code="SI_DIFF_COUPLING",
        name="差分线耦合",
        group="信号",
        unit="%",
        limit_text="至少 70% 的长度两根线要并行走",
        why="差分线分开走的部分失去了抗干扰能力，阻抗也会变。",
        fix_hint="让两根差分线全程保持相同间距并排走线。",
    ),
    RuleInfo(
        code="SI_DIFF_WIDTH_UNIFORMITY",
        name="差分线宽一致性",
        group="信号",
        unit="mm",
        limit_text="同层差分干线线宽偏差不超过 ±10% 且不超过 0.02 mm（焊盘 1.5 mm 扇出区除外）",
        why="差分线中途无故加宽或收窄会引起局部差分阻抗跳变与信号反射，破坏等幅对称性。",
        fix_hint="将同层差分干线锁定为统一目标线宽，仅在芯片焊盘扇出区做必要颈缩。",
    ),
    RuleInfo(
        code="SI_DIFF_GAP_UNIFORMITY",
        name="差分线距一致性",
        group="信号",
        unit="mm",
        limit_text="连续超过 1.0 mm 的区段内差分线距偏离标称耦合距不超过 50%",
        why="差分对中途无故外扩鼓包会削弱奇模耦合，引起差分阻抗漂移与共模噪声转换。",
        fix_hint="收拢外扩分叉区段，保持差分对全程按标称耦合间距紧贴并行。",
    ),
    RuleInfo(
        code="SI_DIFF_ASYMMETRIC_FANOUT",
        name="差分焊盘非对称出线与单边斜拉",
        group="信号",
        unit="mm",
        limit_text="差分对进出焊盘须从焊盘正中心同向等长直出，并以双侧对称 45° 或圆弧向中心线汇合",
        why="差分线偏离焊盘中心出线或采用一根直走另一根单边斜拉的非对称汇合，会在引脚源头引入初相失配并直接转化为共模辐射噪声。",
        fix_hint=(
            "从两焊盘中心沿同轴方向等长引出短桩线，"
            "再按焊盘距与差分距差值的一半做双侧对称 45° 或圆弧聚合进入紧密耦合。"
        ),
    ),
    RuleInfo(
        code="SI_MEANDER_GEOMETRY",
        name="蛇形等长绕线几何规范",
        group="信号",
        unit="mm",
        limit_text=(
            "绕线区保持干线线宽一致、自耦合臂距不小于 3 倍线宽与 3 倍介质厚"
            "（差分门禁要求不小于 3.5 倍且采用相切圆弧）、拐角采用相切圆弧或 45° 倒角"
        ),
        why="绕线臂距过近会产生自耦合提前到达效应，折线锯齿、直角或锐角折弯会增大寄生电容并恶化反射。",
        fix_hint="优先使用相切圆弧蛇形绕线，锁定干线线宽并拉开相邻绕线臂间距。",
    ),
    RuleInfo(
        code="SI_XTAL_PROXIMITY",
        name="晶振禁布区隔离",
        group="信号",
        unit="mm",
        error_limit=1.5,
        limit_text="高速线、模拟敏感线及引脚与晶振器件及晶振网络间距不得小于 1.5 mm",
        why="晶振回路高阻抗且富含基频与谐波辐射，邻近高速或敏感信号会相互串扰甚至导致起振异常。",
        fix_hint="将高速或敏感走线绕离晶振器件及晶振网络至少 1.5 mm，并在晶振外围布置完整地屏蔽。",
    ),
    RuleInfo(
        code="SI_XTAL_BODY_KEEPOUT",
        name="晶振本体双面禁区与内部过孔",
        group="信号",
        unit="处",
        error_limit=0.0,
        limit_text="晶振本体投影区内严禁过孔、铺铜或异网走线，且所在层与正下方相邻铜层须放置禁铺铜区",
        why="晶振内部过孔或正下方铜皮会显著增大寄生电容并耦合地弹与高频干扰，导致频偏甚至停振。",
        fix_hint="删除或移出晶振本体内的过孔与异网走线，并在晶振所在层和正下方相邻铜层放置禁止铺铜区后重建铺铜。",
    ),
    RuleInfo(
        code="SI_ESD_BYPASS_TRACE",
        name="直通式防护器件引脚铜线旁路",
        group="信号",
        unit="mm",
        error_limit=0.0,
        limit_text="直通式 ESD/TVS 器件的同网络进出引脚之间严禁用 PCB 铜走线直接连通",
        why=(
            "在 PCB 上将直通式 ESD 的进出脚直接用铜线短接，"
            "会让静电浪涌绕过内部 TVS 钳位节点直击主控芯片，使静电防护完全失效。"
        ),
        fix_hint=(
            "断开并删除直通式 ESD 同网进出脚之间的桥接铜线，"
            "保持外部接口进一侧引脚、芯片出另一侧引脚的物理穿通拓扑。"
        ),
    ),
    RuleInfo(
        code="SI_PWR_THIN_FEED",
        name="电源供电走线过细穿行",
        group="信号",
        unit="mm",
        warn_limit=0.30,
        limit_text=(
            "供电电源走线连续超过 1.2 mm 时线宽应不小于 0.30 mm"
            "（细间距小焊盘 1.2 mm 内扇出除外）"
        ),
        why="细长电源线尤其是从通孔或信号焊盘夹缝中穿行时寄生电感与直流电阻大，易引起压降跌落、局部发热并耦合电源噪声。",
        fix_hint=(
            "将供电走线加宽至 0.30 mm 以上；"
            "若表层焊盘间空间受限，应就近打过孔换到底层或电源层用宽铜线连接。"
        ),
    ),
    RuleInfo(
        code="SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        name="走线直角或锐角折弯",
        group="信号",
        unit="°",
        warn_limit=120.0,
        error_limit=95.0,
        limit_text=(
            "同层走线拐角内角应不小于 120°（推荐 135° 钝角或圆弧），"
            "内角不超过 95° 为严重违规"
        ),
        why="直角或锐角折弯会导致局部有效线宽突变、寄生电容增大与高频相位反射，锐角内侧还易形成药水残留酸蚀陷阱。",
        fix_hint="将直角或锐角拐角改为两段 45° 钝角倒角（内角 135°）或相切圆弧过渡。",
    ),
    RuleInfo(
        code="SI_SAME_NET_REDUNDANT_LOOP",
        name="同网络走线冗余环路或分叉残桩",
        group="信号",
        unit="mm",
        limit_text="高速与信号网络应保持单一清晰路径，严禁同网重叠双线、局部闭合自环或悬空分叉残桩",
        why="同网络并联闭合小环路或悬空分叉残桩会引入谐振陷波、多径延时干涉与涡流磁耦合，严重恶化信号眼图。",
        fix_hint="清理重复叠画的多余铜线段与悬空残桩，保留单一路径完成端到端连接。",
    ),
    RuleInfo(
        code="SI_PAD_BLOAT_WITHOUT_TAPER",
        name="粗走线压小焊盘未做泪滴或铺铜过渡",
        group="信号",
        unit="mm",
        warn_limit=0.45,
        limit_text="接入小尺寸贴片焊盘的走线不宜超过焊盘窄边的 1.25 倍且偏心外溢",
        why="盲目加粗走线直接压在小焊盘上会导致圆头铜皮外溢偏心，减小邻脚阻焊桥安全间距并造成回流焊散热不均与立碑风险。",
        fix_hint="恢复焊盘处匹配线宽，改用几何渐变铜皮或锥形泪滴扇出连接过孔与贴片焊盘。",
    ),
    RuleInfo(
        code="SI_RETURN_GROUND_CROWDING",
        name="高速走线紧贴邻近器件挤断回流地",
        group="信号",
        unit="mm",
        warn_limit=0.45,
        limit_text="高速或绕线走线距异网络邻近器件焊盘净距应不小于 2 倍线宽且不小于 0.45 mm",
        why="高速线或蛇形绕线紧贴旁路器件焊盘走线时，两侧共面参考地铜会被间距挖空挤断，迫使回流绕远并激增串扰。",
        fix_hint=(
            "将高速走线或等长绕线向空旷区平移，"
            "与邻近无关器件焊盘留出至少 0.45 mm 以上的共面回流地通道。"
        ),
    ),
    RuleInfo(
        code="SI_HS_PATH_XTALK",
        name="高速路径串扰隔离",
        group="信号",
        unit="mm",
        limit_text=(
            "不同高速路径或异组差分对并行超 1.0 mm 时净距不小于 3 倍线宽与 3 倍差分距，"
            "且串扰不超标"
        ),
        why="高速数据线或不同差分对靠得太近会产生强近端与远端串扰，压缩眼图裕量并诱发误码。",
        fix_hint="拉开异组高速路径与引脚扇出间距至 3 倍线宽以上，必要时换层并以完整地平面隔离。",
    ),
    RuleInfo(
        code="GND_NOISE_BOUNCE",
        name="敏感端地弹噪声",
        group="信号",
        unit="mV",
        warn_limit=GND_NOISE_ANALOG_WARN_MV,
        error_limit=GND_NOISE_ANALOG_ERROR_MV,
        limit_text=(
            f"模拟敏感端 ≥{GND_NOISE_ANALOG_ERROR_MV:g} mV 为严重，"
            f"≥{GND_NOISE_ANALOG_WARN_MV:g} mV 为警告（数字端 30 / 60 mV）"
        ),
        why=(
            "开关电源或高速驱动回流经过公共铜皮阻抗与过孔电感，"
            "会在相邻模拟/时钟参考地引脚上叠加共阻抗噪声电压。"
        ),
        fix_hint=(
            "在攻击源与敏感端之间补充 GND 缝合过孔、避开地平面缝隙，"
            "并在开关回流环路就近布置低感退耦电容。"
        ),
    ),
    RuleInfo(
        code="GND_PLANE_ANTIRESONANCE",
        name="地平面反谐振阻抗峰",
        group="信号",
        unit="mΩ",
        limit_text="宽频段内应避免去耦回路与平面电容形成高 Q 反谐振尖峰",
        why=(
            "去耦电容串联电感与板级层间分布电容并联谐振时，"
            "局部地平面阻抗会急剧抬升，放大特定频点的地弹与辐射。"
        ),
        fix_hint=(
            "混合搭配不同容值/小封装退耦电容并缩短过孔引出长度，"
            "在谐振热点处增加层间地缝合过孔降低 Q 值。"
        ),
    ),
)


def _layout(code: str, name: str, subject: str, why: str, fix: str) -> RuleInfo:
    limit = LAYOUT_LIMITS[code]
    return RuleInfo(
        code,
        name,
        "物理",
        unit=limit.unit,
        warn_limit=limit.value,
        limit_text=f"{subject}{limit.label}",
        why=why,
        fix_hint=fix,
    )


_LAYOUT_RULES = (
    _layout(
        "LAY_PROTECTION_STUB",
        "接口保护支线过长",
        "绕到保护器件的单程支线",
        "静电沿长支线泄放时，芯片脚仍可能先出现足以损坏接口的高电压。",
        "把保护器件移到接口边，先经过保护焊盘再走向芯片，不单独拉长支线。",
    ),
    _layout(
        "LAY_PROTECTION_ORDER",
        "接口到保护器件比到芯片更远",
        "保护路径比芯片路径多出的长度",
        "插拔时的电压尖峰可能先到芯片，保护器件来不及把电流引到地。",
        "删除从芯片侧折返的支线，让接口走线先经过保护焊盘再到芯片。",
    ),
    _layout(
        "LAY_PROTECTION_RETURN",
        "接口保护接地绕远",
        "保护器件比芯片多走的接地距离",
        "静电泄放时，过长的接地路径会抬高保护器件的地电位，减弱保护效果。",
        "把接地过孔移到保护器件地脚旁，直接接到与接口地脚连通的整片地铜。",
    ),
    _layout(
        "LAY_DECOUPLING_MISSING",
        "电源脚缺少就地供电的小电容",
        "同一电源与回流地之间的高频电容",
        "芯片开关瞬间得不到电流补充，电压可能突然下降，导致复位或读数跳动。",
        "按芯片手册选去耦电容，在该电源脚旁补放一颗，另一端就近接对应地脚。",
    ),
    _layout(
        "LAY_DECOUPLING_OPEN",
        "电容到芯片的供电回路不完整",
        "经电容往返供电脚和地脚的铜路",
        "电容只有一端接通时，无法在电流突变时给芯片及时补电。",
        "重建铺铜，分别高亮电源和地网络，把断开的焊盘补线或打孔接到同网铜皮。",
    ),
    _layout(
        "LAY_DECOUPLING_LENGTH",
        "电容到电源脚的回路太长",
        "完整供电回路长度",
        "电流绕远会使电容来不及补电，芯片可能偶发复位或通信出错。",
        "把电容移到供电脚与地脚旁，两端直接接短线；换层时两端各就近放一个过孔。",
    ),
    _layout(
        "LAY_DECOUPLING_AREA",
        "电容的供电线与回流线分得太开",
        "供电回路包围面积",
        "去、回两条路离得太远，电流变化时容易干扰周围走线，电源也更易波动。",
        "让供电线与地线靠拢并排走，避开地铜开槽；换层时把两端的过孔放在一起。",
    ),
    _layout(
        "LAY_FEEDBACK_LENGTH",
        "稳压芯片的反馈电阻离引脚太远",
        "反馈引脚到分压电阻的铜路",
        "细长的反馈线容易拾取干扰，稳压芯片会误判电压，导致输出起伏。",
        "把两颗分压电阻一起移到反馈脚旁，缩短从反馈脚到电阻中点的走线。",
    ),
    _layout(
        "LAY_FEEDBACK_CLEARANCE",
        "稳压反馈线靠近开关铜皮或电感",
        "上下层叠看时的边缘间距",
        "开关电压跳变和电感磁场可能扰动反馈电压，造成电源纹波或输出不稳。",
        "叠加显示相关铜层，把反馈线移出电感正下方，并绕开开关铜皮边缘。",
    ),
    _layout(
        "LAY_SHUNT_SHARED",
        "电流检测线与大电流走线共用一段铜",
        "焊盘外共用的铜路",
        "大电流在线上产生的额外压降也会被测进去，电流读数会偏大，保护可能误动作。",
        "断开从大电流线中途引出的检测线，从采样电阻两端焊盘的内侧各自单独引线。",
    ),
    _layout(
        "LAY_THERMAL_VIAS",
        "芯片底部焊盘缺少接通地铜的散热孔",
        "焊盘下接到另一层地铜的孔",
        "热量积在芯片底部，满载时可能降速、关断或缩短寿命。",
        "按封装手册在裸露焊盘内布置同网散热孔，接通内层或背面地铜，核对塞孔工艺。",
    ),
    _layout(
        "LAY_POUR_NECK",
        "两大片铜皮只靠一小段窄铜连接",
        "本层最窄连接宽度",
        "电流挤过窄处时可能局部发热、压降变大；蚀刻偏差还可能使连接断开。",
        "移开挤占此处的走线或过孔，放宽铺铜边界后重建铺铜；不要减小异网安全间距。",
    ),
    _layout(
        "LAY_PAD_SPOKES",
        "功率焊盘连接铜皮的细线总宽不足",
        "焊盘四周连接线合计宽度",
        "供电电流集中在几根细线上，焊盘附近可能发热或掉电压。",
        "选中铺铜，在属性中加宽焊盘连接线或按焊接工艺改为全连接，再重建铺铜。",
    ),
    _layout(
        "LAY_SENSITIVE_CLEARANCE",
        "快速变化的信号靠近敏感器件",
        "本层或相邻层的平面净距",
        "快速变化的电压会干扰附近器件，可能让晶振起振困难或让基准电压波动。",
        "叠加显示器件所在层与相邻层，把干扰走线移到器件投影范围以外并留出净距。",
    ),
    _layout(
        "LAY_CRYSTAL_VIA",
        "晶振内部存在过孔",
        "晶振本体投影区内的过孔数",
        "晶振内部打过孔会引入额外寄生电容与串扰通道，还可能破坏晶振下方屏蔽与焊接平整度，导致起振困难或频偏。",
        "将晶振投影区内的过孔移出晶振封装外围，GND 屏蔽孔布置在晶振外侧包地环上。",
    ),
    _layout(
        "LAY_CRYSTAL_NEXT_LAYER_VOID",
        "晶振下一层未做挖空处理",
        "晶振投影区在下一层的覆铜/走线重叠面积",
        "晶振正下方相邻层若存在大面积铺铜或走线，会增大晶振引脚对地寄生电容并耦合地弹噪声，影响起振裕量与频稳度。",
        "在晶振相邻下一层的晶振投影区域添加禁止铺铜/挖空区，并避开该区域走线后重建铺铜。",
    ),
    _layout(
        "LAY_CRYSTAL_THIN_POUR",
        "晶振内部存在细铺铜铜线",
        "晶振内部渗入铺铜的最窄宽度",
        "铺铜渗入晶振焊盘之间形成细铜条或碎铜时，易充当高频耦合天线并造成寄生电容不对称，同时存在蚀刻脱落风险。",
        "在晶振本体内部添加禁止铺铜区或调大孤铜移除/铺铜间距规则，消除内部细铜条后重建铺铜。",
    ),
    _layout(
        "BATTERY_B_MINUS_DIRECT_GND_SHORT",
        "电池负极 B- 直接与系统 GND 共地/短接风险",
        "B- 直连系统地处数",
        "电池负极 B- 直接与板卡系统 GND 共地会旁路锂电保护芯片（如 DW01/XB 等）的"
        "过放/过流/短路保护，接入外部端口或排针时存在短路与反灌风险。",
        "断开 B- 与系统 GND 的直连，使电池负极 B- 经保护管或采样电阻后再接入系统 GND。",
    ),
    _layout(
        "EXTERNAL_PORT_MISSING_ESD_PROTECTION",
        "外部端口/排针缺少 ESD/TVS 防护",
        "未防护接口信号线数",
        "外部接口或排针信号线直接暴露在板边，缺少 ESD/TVS 二极管或串联限流保护时"
        "容易在插拔静电放电中击穿芯片引脚。",
        "在接口 2 mm 以内就近增加低寄生电容 TVS/ESD 阵列，并在「滤波防护」选型器中"
        "生成选型搜索关键词。",
    ),
    _layout(
        "EXTERNAL_HEADER_UNPROTECTED_POWER",
        "外部排针直出电源轨缺少过流/防反接保护",
        "直出未保护电源轨数",
        "外部排针直接引出电源轨且缺少保险丝、自恢复 PTC、防反接二极管或限流开关时，"
        "外部误短接或反接可能拉塌系统供电或烧毁走线。",
        "在电源支路靠近排针处串联自恢复保险丝（PTC）、防反接二极管或限流开关芯片，"
        "并在丝印上标注极性。",
    ),
    _layout(
        "LAY_ACUTE_ANGLE",
        "走线存在锐角折弯（酸蚀陷阱）",
        "同层走线拐角内角",
        "小于 90° 的锐角内侧在蚀刻工艺中"
        "易残留药水形成酸蚀陷阱（Acid Trap）导致铜箔过蚀断线，同时在高频下引起局部阻抗突变。",
        "将锐角折弯修改为 135° 钝角（45° 倒角）或平滑圆弧走线过渡。",
    ),
    _layout(
        "LAY_VIA_IN_PAD",
        "未塞孔过孔落入焊盘或距焊盘过近（吸锡风险）",
        "贴片焊盘铜皮到未盖油未塞孔过孔的边缘净距",
        "未树脂塞孔且未阻焊盖油的"
        "过孔直接打在 SMD 焊盘内或过近时，回流焊熔融锡膏会沿过孔毛细吸锡，造成虚焊、少锡或立碑。",
        "将过孔移出焊盘并保持足够阻焊桥净距，或在板厂工艺中采用过孔盖油/树脂塞孔电镀填平（POFV）。",
    ),
    _layout(
        "LAY_COPPER_EDGE_CLEARANCE",
        "铜皮或走线距板边净距不足",
        "铜图形到板框边缘的最短距离",
        "走线或铜皮距板边过近在数控铣边"
        "或 V-CUT 分板时易出现侧边露铜、铜箔起翘分层或与金属外壳短接风险。",
        "将贴近板边的走线向板内平移，或内缩铺铜边框后重建铺铜，留足板边工艺安全距。",
    ),
    _layout(
        "LAY_TOMBSTONE_ASYMMETRY",
        "小封装阻容两端热连接不对称（立碑风险）",
        "两焊盘外接铜宽度之比",
        "0201/0402/0603 阻容"
        "一端直连大面积铺铜而另一端仅接细线时，回流焊两端熔锡不同步极易产生拉偏或立碑。",
        "在大铜皮侧改用细颈引出或热风十字焊盘（Thermal Relief）连接，"
        "使两端焊盘的散热铜宽尽量对称。",
    ),
    _layout(
        "LAY_MOUNTING_HOLE_KEEPOUT",
        "安装孔周边器件距孔边过近",
        "器件本体到安装孔钻孔边缘的最短距离",
        "器件过于靠近安装孔边缘在锁付螺钉帽、垫片或铜柱时极易被压损、刮伤或引发绝缘击穿短路。",
        "将该器件移出安装孔螺钉帽禁布区，并在机械层/丝印层绘制螺钉禁布圈以防误放。",
    ),
    _layout(
        "LAY_COMPONENT_EDGE_CLEARANCE",
        "贴片器件距板边工艺距不足",
        "贴片器件外廓到板框边缘的最短距离",
        "无工艺边时贴片器件"
        "过近板边会被 SMT 导轨顶撞或受分板机械应力导致陶瓷电容/芯片隐裂。",
        "将非板边接口类贴片器件向板内平移，或确认拼板外侧已预留足够宽度的工艺边。",
    ),
    _layout(
        "LAY_3W_CROSSTALK_SPACING",
        "高速或时钟线并行间距不满足 3W 原则",
        "相邻平行走线边缘净距与线宽之比",
        "高速或时钟线与邻近异网走线长距离并行且边缘净距"
        "不足 2 倍线宽（中心距 3W）时，互容互感耦合显著增大，易引发串扰与时序抖动。",
        "拉开并行走线边缘净距至 2 倍线宽以上（中心距 ≥ 3W），"
        "或缩短并行段长度并利用参考地平面隔离。",
    ),
    _layout(
        "LAY_20H_PLANE_PULLBACK",
        "电源平面相对相邻地平面内缩不足 20H",
        "电源层相对相邻地层外边缘内缩量与介质厚度之比",
        "多层板内层电源平面未相对相邻地平面外边缘内缩"
        "足够介质厚度倍数时，边缘交变电场易向外辐射导致 EMI 超标。",
        "将内层电源铺铜外框相对相邻地平面边界向内缩进至 20 倍层间介质厚度以上，"
        "或沿板边布置密集接地缝合过孔。",
    ),
    _layout(
        "LAY_HS_PLANE_SPLIT_CROSSING",
        "高速信号线跨越相邻参考平面分割缝",
        "高速走线正下方缺少连续参考平面的跨缝长度",
        "高速、时钟或差分线跨越相邻参考平面分割缝会迫使高频回流绕远，引发阻抗突变、信号反射与强电磁辐射。",
        "调整走线路径使其全程位于完整参考地/电源平面投影内，或合并相关参考铜皮消除跨缝。",
    ),
    _layout(
        "LAY_RETURN_VIA_DISTANCE",
        "高速信号换层过孔缺少就近伴随回流地过孔",
        "高速换层过孔到最近同层间参考地过孔的中心距",
        "高速信号换层时若旁侧缺少就近接地过孔"
        "提供回流通道，回流电流被迫绕行整个平面，显著恶化信号完整性与 EMI。",
        "在高速信号换层过孔旁 1.27–2.54 mm 以内紧邻添加 1–2 个连接两参考层的 GND 缝合过孔。",
    ),
    _layout(
        "LAY_HS_STUB_LENGTH",
        "高速信号存在过长分支残桩（Stub）",
        "高速网络末端悬空分支或测试点支线长度",
        "高速信号线上拉出的悬空分叉残桩或过长"
        "测试点支线会产生末端开路反射与谐振陷波，严重压缩信号眼图裕量。",
        "删除多余悬空分支线段，并将测试点直接串接在主干走线上以消除分支残桩。",
    ),
    _layout(
        "LAY_DIFF_INTRA_SKEW",
        "高速差分对内 P/N 等长偏差超限",
        "差分对正负两根走线总长度差",
        "差分对内 P/N 走线长度偏差过大会引入相位偏移"
        "并将差模信号转化为共模噪声，导致眼图闭合与辐射超标。",
        "在较短的一侧差分线上就近增加规范的 45°/圆弧蛇形绕线，使 P/N 对内长度差收敛至允许范围内。",
    ),
    RuleInfo(
        "GATE_MAX_LAYOUT_FINDINGS",
        "布局风险超出允许数量",
        "签核",
        unit="处",
        why="布局风险数量超出本项目允许值，或有应核对但缺少铜路证据的项目。",
        fix_hint="逐项定位布局提示，更新封装和铺铜后重新检查，核对项目允许的风险数量。",
    ),
)


_SIGNOFF_RULES: tuple[RuleInfo, ...] = (
    RuleInfo(
        "CI_CONFIG_ERROR",
        "检查配置错误",
        "签核",
        why="签核配置、目标或板文件路径有误，检查无法运行。",
        fix_hint="在签核空间重新选择检查方案，或检查工程设置里的板文件。",
    ),
    RuleInfo(
        "INTEGRITY_SOURCE_MUTATED",
        "板文件在检查中被修改",
        "签核",
        why="检查过程中板文件发生了变化，结果不可信。",
        fix_hint="保存设计后重新运行预检。",
    ),
    RuleInfo(
        "INTEGRITY_PARSE_ERROR",
        "板文件无法解析",
        "签核",
        why="板文件损坏或格式不受支持，无法进行任何检查。",
        fix_hint="在嘉立创 EDA 中重新保存或导出板文件后再试。",
    ),
    RuleInfo(
        "INTEGRITY_PARSE_WARNING",
        "板文件解析提示",
        "签核",
        why="部分图元没有被识别，相关区域的结果可能不完整。",
        fix_hint="查看解析告警，确认被忽略的对象不影响电源和高速网络。",
    ),
    RuleInfo(
        "BOM_DUPLICATE_REFDES",
        "位号重复",
        "签核",
        why="多个器件使用同一个位号，贴片和采购时会混淆。",
        fix_hint="在嘉立创 EDA 中重新编号器件位号。",
    ),
    RuleInfo(
        "BOM_REQUIRED_FIELD",
        "BOM 字段缺失",
        "签核",
        why="缺少料号等必填信息，采购和贴片无法进行。",
        fix_hint="在器件属性中补全缺失字段。",
    ),
    RuleInfo(
        "BOM_DISALLOWED_DNP_NET",
        "不贴器件接在关键网络",
        "签核",
        why="标记为不贴的器件连接在必须工作的网络上，可能导致电路不完整。",
        fix_hint="确认该器件是否需要贴装，或调整受保护网络清单。",
    ),
    RuleInfo(
        "GATE_MAX_CRITICAL_ECN",
        "关键改动过多",
        "签核",
        why="与对比版本相比，关键改动数量超过了允许值，需要重新评审。",
        fix_hint="在审查空间逐条核对关键改动，必要时拆分成多次提交。",
    ),
    RuleInfo(
        "GATE_MAX_HIGH_ECN",
        "重要改动过多",
        "签核",
        why="与对比版本相比，重要改动数量超过了允许值。",
        fix_hint="在审查空间逐条核对重要改动。",
    ),
    RuleInfo(
        "GATE_MAX_IR_DROP_MV",
        "电源压降超出预算",
        "签核",
        unit="mV",
        why="电源压降超过了签核方案中设定的上限。",
        fix_hint="回到物理空间查看压降最大的位置，按建议加宽走线或补过孔。",
        aliases=("PHY_IR_DROP_MAX", "GATE_IR_DROP_MAX"),
    ),
    RuleInfo(
        "GATE_IR_DROP_REGRESSION_MV",
        "电源压降变差",
        "签核",
        unit="mV",
        why="与对比版本相比，压降增加超过了允许值，说明这次改动让供电变差了。",
        fix_hint="在审查空间查看哪些电源走线被改窄或删除。",
    ),
    RuleInfo(
        "GATE_IR_DROP_REGRESSION_PCT",
        "电源压降变差",
        "签核",
        unit="%",
        why="与对比版本相比，压降增加比例超过了允许值。",
        fix_hint="在审查空间查看哪些电源走线被改窄或删除。",
    ),
    RuleInfo(
        "GATE_RETURN_SPLIT_INCREASE",
        "跨分割问题增加",
        "签核",
        why="与对比版本相比，高速线跨地平面缝隙的地方变多了。",
        fix_hint="在物理空间的「地平面跨分割」中定位新增的问题。",
    ),
    RuleInfo(
        "GATE_MAX_IMPEDANCE_VIOLATIONS",
        "阻抗问题过多",
        "签核",
        why="阻抗不合格的高速线数量超过了允许值。",
        fix_hint="在物理空间的「阻抗与差分」中按建议调整线宽或线距。",
    ),
    RuleInfo(
        "GATE_MAX_TEMP_RISE_C",
        "温升超出预算",
        "签核",
        unit="K",
        why="电源网络最高温升超过了签核方案设定的上限。",
        fix_hint="在物理空间打开温度视图，扩大发热区域铺铜并加散热过孔。",
    ),
    RuleInfo(
        "CONSTRAINT_BOARD_SIZE_WIDTH",
        "板宽超限",
        "签核",
        unit="mm",
        limit_text="PCB 外框宽度不得超过项目规则设定的最大允许板宽",
        why=(
            "板宽超出设定上限会导致装入外壳时发生机械结构干涉、"
            "超出导轨或测试治具夹持范围，或跨入更高一档的制板打样计价尺寸区间。"
        ),
        fix_hint="在嘉立创 EDA 板框层缩小板外形宽度，或在 S4 项目规则中更新最大允许板宽。",
    ),
    RuleInfo(
        "CONSTRAINT_BOARD_SIZE_HEIGHT",
        "板高超限",
        "签核",
        unit="mm",
        limit_text="PCB 外框高度不得超过项目规则设定的最大允许板高",
        why=(
            "板高超出设定上限会导致装入外壳时发生机械结构干涉、"
            "超出导轨或测试治具夹持范围，或跨入更高一档的制板打样计价尺寸区间。"
        ),
        fix_hint="在嘉立创 EDA 板框层缩小板外形高度，或在 S4 项目规则中更新最大允许板高。",
    ),
    RuleInfo(
        "CONSTRAINT_EDGE_CLEARANCE",
        "离板边太近",
        "签核",
        unit="mm",
        limit_text="走线、过孔、铺铜及普通器件焊盘距板框边缘应不小于设定净空（压边接口焊盘自动豁免）",
        why=(
            "数控铣刀分板公差通常要求 0.20–0.30 mm 净空，V-CUT 割槽分板要求 ≥ 0.40 mm 净空；"
            "铜皮或过孔距板边过近在分板时易产生铜丝毛刺、板边基材分层，"
            "或造成侧边露铜与金属外壳短接。"
        ),
        fix_hint=(
            "将靠近板边的走线或过孔向板内平移，或内缩铺铜边框并按 Shift+B 重建铺铜；"
            "也可按实际拼板分板工艺在 S4 项目规则中调整板边最小净空。"
        ),
    ),
    RuleInfo(
        "CONSTRAINT_MIN_TRACE_WIDTH",
        "走线过细",
        "签核",
        unit="mm",
        limit_text="铜走线宽度应不小于全局最小线宽或该网络的专属最小线宽",
        why=(
            "过细走线在药水蚀刻公差下容易出现侧蚀过窄甚至断线开路；"
            "电源或地走线偏细还会显著增大直流电阻，引起额外压降与焦耳发热。"
        ),
        fix_hint=(
            "在嘉立创 EDA 中加宽高亮定位的走线段，"
            "或在 S4 项目规则中调整全局或按网络的最小线宽要求。"
        ),
        aliases=("DRC_MIN_TRACE_WIDTH",),
    ),
    RuleInfo(
        "CONSTRAINT_MIN_VIA_COUNT",
        "过孔数量不足",
        "签核",
        unit="个",
        limit_text="指定网络的过孔总数应不少于项目规则设定的下限",
        why=(
            "单个过孔孔壁镀铜厚度通常仅约 20 µm，安全载流能力有限且伴随约 0.5–1 nH 寄生电感；"
            "并联过孔数量不足会导致局部孔壁过热、层间压降偏大，或削弱地平面的回流缝合效果。"
        ),
        fix_hint=(
            "在大电流引脚附近连接同网络铜皮的位置并联补充缝合过孔，"
            "或在 S4 项目规则中调整该网络的最少过孔数量。"
        ),
    ),
    RuleInfo(
        "CONSTRAINT_KEEPOUT_OVERLAP",
        "进入禁止区域",
        "签核",
        unit="mm²",
        limit_text="受限图元与对应类型禁布区的重叠面积须为 0 mm²",
        why=(
            "禁布区用于保障天线射频净空以防频偏失谐、留出高压隔离与爬电开槽距离、"
            "挖空电感正下方铜皮以避免涡流损耗发热，或预留安装孔与屏蔽罩机械避让空间；"
            "其中仅勾选禁铺铜的区域只限制覆铜多边形填充，勾选禁布线或禁过孔的区域则分别限制走线与过孔侵入。"
        ),
        fix_hint=(
            "在嘉立创 EDA 中将高亮走线、过孔或焊盘移出禁布区边界，"
            "或内缩覆铜轮廓后按 Shift+B 重建铺铜；"
            "若该区域原本仅需避让铺铜，可在 EDA 禁布区属性中调整禁止对象勾选项，"
            "或在检查器中添加豁免、修改 S4 项目规则。"
        ),
    ),
    RuleInfo(
        "CONSTRAINT_REQUIRED_BOM_FIELD",
        "BOM 字段缺失",
        "签核",
        limit_text="所有参与贴装的元器件均应填写项目规则要求的 BOM 必填属性字段",
        why=(
            "缺少制造商料号、商城编号或规格值等必填 BOM 字段时，"
            "SMT 备料采购与贴片机编程容易发生漏买、错料或人工核对停线。"
        ),
        fix_hint=(
            "在嘉立创 EDA 器件属性面板或 BOM 表中补全缺失字段，"
            "或在 S4 项目规则中调整必填 BOM 字段清单。"
        ),
    ),
    RuleInfo(
        "CONSTRAINT_DISALLOWED_DNP_NET",
        "不贴器件接在禁止网络",
        "签核",
        limit_text="禁止不贴（DNP）网络列表中的关键通路不得连接标记为不贴装的串联或核心器件",
        why=(
            "关键供电轨、时钟线或复位通路上若误将串联电阻、磁珠、电感或核心芯片标为不贴装，"
            "SMT 贴片后将直接造成供电断路或系统无法起振工作。"
        ),
        fix_hint=(
            "在嘉立创 EDA 器件属性中取消误设的不贴装标记以恢复正常贴片；"
            "若为预留调试旁路支路，可在检查器中按位号添加豁免，"
            "或在 S4 项目规则中调整禁止不贴网络列表。"
        ),
    ),
    RuleInfo(
        "WAIVER_EXPIRED",
        "豁免已过期",
        "签核",
        why="之前批准的豁免已经过期，相关问题重新计为未通过。",
        fix_hint="修复对应问题，或重新申请豁免。",
    ),
    RuleInfo(
        "NATIVE_DRC_VIOLATION",
        "DRC 违规",
        "签核",
        why="嘉立创 EDA 自带的设计规则检查发现了违规。",
        fix_hint="在嘉立创 EDA 中打开 DRC 面板逐条处理。",
    ),
    RuleInfo(
        "GATE_MAX_PADCHECK_ERRORS",
        "焊盘与阻焊检查错误超限",
        "签核",
        unit="处",
        why="真多边形焊盘、阻焊桥、挖槽或体下露铜错误数量超过了项目允许值。",
        fix_hint="逐项定位重叠焊盘、缺失阻焊桥或挖槽干涉位置并调整布局封装。",
    ),
    RuleInfo(
        "GATE_MIN_DFM_SCORE",
        "制造预检评分低于要求",
        "签核",
        unit="分",
        why="局部铜皮与制造预检综合得分低于签核方案设定的最低分。",
        fix_hint="优先处理线宽、间距、孔环、丝印压焊盘和锐角折弯等扣分项。",
    ),
    RuleInfo(
        "GATE_3D_COLLISION",
        "三维器件实体干涉",
        "签核",
        unit="处",
        why="三维模型核验发现器件实体发生穿透或浮高异常，可能无法正常贴装或合壳。",
        fix_hint="拉开干涉器件间距、调整器件高度或补全缺失的三维封装模型。",
    ),
)


_ELECTRICAL_RULES: tuple[RuleInfo, ...] = (
    # Schematic ERC (E001-E008, W001-W003)
    RuleInfo(
        "E001",
        "电源引脚未连接",
        "签核",
        limit_text="所有电源与接地引脚均应接入对应供电或地网络",
        why="芯片电源或地引脚悬空会导致器件无法上电、逻辑紊乱，甚至经输入保护二极管倒灌烧毁。",
        fix_hint="将悬空的电源或地引脚连接到对应的电源符号或地网络。",
    ),
    RuleInfo(
        "E002",
        "输出引脚直连冲突",
        "签核",
        limit_text="同一网络不应存在多个推挽输出引脚直接驱动",
        why="多个输出端在同一网络同时驱动高低电平时会产生总线争用和大短路电流，损坏驱动口。",
        fix_hint="核对网络标签是否误重名，必要时改用开漏输出、三态控制或加入隔离缓冲。",
    ),
    RuleInfo(
        "E003",
        "未连接引脚缺少悬空标记",
        "签核",
        limit_text="未使用的器件引脚应放置不连接标记",
        why="未连线且未标注悬空的引脚难以区分是有意空置还是漏连，容易遗漏关键控制线。",
        fix_hint="确认该引脚无需使用后放置不连接标记，若为漏连则补接对应网络。",
    ),
    RuleInfo(
        "E004",
        "单引脚孤立网络",
        "签核",
        limit_text="有效信号或电源网络至少应连接两个引脚",
        why="仅连接单个引脚的网络通常源于网络标签拼写不一致、大小写差异或漏接对端器件。",
        fix_hint="检查同名网络标签的拼写与页面作用域，补齐缺失的连接端点。",
    ),
    RuleInfo(
        "E005",
        "不同电源或电源对地短接",
        "签核",
        limit_text="不同电压轨之间及电源与地之间不得直接短接",
        why="不同电源轨或电源与地直接短接会在上电瞬间引发过流短路，烧毁稳压芯片或铜皮。",
        fix_hint="检查电源符号、网络端口和跨页标签，断开误连的电源或地网络。",
    ),
    RuleInfo(
        "E006",
        "原理图导线端点悬空",
        "签核",
        limit_text="每段导线端点应准确落到引脚、节点或网络标签上",
        why="导线未对准引脚尖端时在视觉上看似相连、实则断路，导出网表后会丢失该连接。",
        fix_hint="放大原理图将导线端点拖动吸附至引脚尖端或交点，删除多余碎线。",
    ),
    RuleInfo(
        "E007",
        "原理图位号重复",
        "签核",
        limit_text="同一工程内每个器件位号应唯一",
        why="多个符号共用同一位号会导致网表合并错乱、PCB 封装冲突及贴片错料。",
        fix_hint="在原理图中执行重新编号，确保每个器件位号唯一。",
    ),
    RuleInfo(
        "E008",
        "器件封装或引脚映射异常",
        "签核",
        limit_text="原理图符号引脚号应与绑定封装焊盘号一一对应",
        why="缺少封装或引脚编号不匹配会导致导入 PCB 时丢失器件或引脚错接。",
        fix_hint="为器件绑定正确的封装，并核对符号引脚号与封装焊盘号的对应关系。",
    ),
    RuleInfo(
        "W001",
        "输入引脚悬空提示",
        "签核",
        limit_text="数字或模拟输入引脚应接驱动源或确定上下拉电平",
        why="高阻输入引脚悬空时易受干扰产生随机翻转、增大静态功耗或引起逻辑误触发。",
        fix_hint="按芯片手册为闲置输入引脚加上拉/下拉电阻或接至固定电平。",
    ),
    RuleInfo(
        "W002",
        "孤立网络标签或未引用端口",
        "签核",
        limit_text="网络标签和端口应与至少一处有效引脚连通",
        why="仅出现一次的标签或未匹配端口往往表示拼写笔误或删线残留，可能隐藏断连。",
        fix_hint="核对标签名称是否与其他页面或器件匹配，无用标签应及时清理。",
    ),
    RuleInfo(
        "W003",
        "电源网络缺少驱动源标识",
        "签核",
        limit_text="供电网络应连接电源输出引脚或电源驱动标识",
        why="仅连接电源输入脚而无明确电源输出源时，无法确认该电压轨是否已由稳压器或接口供电。",
        fix_hint="检查该电压轨是否已接入电源芯片输出端或供电接口，必要时补充电源标识。",
    ),
    # Schematic-to-PCB parity netcheck
    RuleInfo(
        "PAD_NET",
        "焊盘网络归属异常",
        "签核",
        why="PCB 焊盘记录的网络与网表预期不一致，可能导致电路连通错误。",
        fix_hint="在嘉立创 EDA 中执行从原理图更新 PCB，重新同步网络归属。",
        aliases=("NETCHECK_PAD_NET",),
    ),
    RuleInfo(
        "NET_MISMATCH",
        "原理图与 PCB 引脚网络不一致",
        "签核",
        why="同一器件引脚在原理图与 PCB 中归属不同网络，制板后会出现功能失效或短路。",
        fix_hint="比对原理图与 PCB 引脚网络，更新导入变更并重新核对布线。",
        aliases=("NETCHECK_NET_MISMATCH",),
    ),
    RuleInfo(
        "NO_PAD",
        "原理图引脚在 PCB 中缺少对应焊盘",
        "签核",
        why="原理图已连接的引脚在 PCB 封装中找不到对应焊盘，导出制造文件后会开路。",
        fix_hint="检查封装焊盘编号是否与符号引脚号一致，修正封装后重新更新 PCB。",
        aliases=("NETCHECK_NO_PAD",),
    ),
    RuleInfo(
        "EXTRA_PAD",
        "PCB 存在原理图未定义的多余焊盘",
        "签核",
        why="PCB 封装多出的焊盘可能未受原理图约束，容易误连网络或遗漏接地。",
        fix_hint="确认多余焊盘是否为固定脚或散热焊盘，并在原理图符号中补齐映射。",
        aliases=("NETCHECK_EXTRA_PAD",),
    ),
    RuleInfo(
        "NO_FOOTPRINT",
        "原理图器件在 PCB 中缺少封装",
        "签核",
        why="原理图中的有效器件未出现在 PCB 版面上，打样后将缺少该元器件。",
        fix_hint="为器件指定有效封装并执行导入变更，将其放置到 PCB 板内。",
        aliases=("NETCHECK_NO_FOOTPRINT",),
    ),
    RuleInfo(
        "NO_SYMBOL",
        "PCB 存在原理图未定义的器件",
        "签核",
        why="PCB 上多出的器件未在原理图中登记，容易造成 BOM 漏料或网表失配。",
        fix_hint="确认该器件是否需保留；若需保留请在原理图中补建符号，否则删除多余封装。",
        aliases=("NETCHECK_NO_SYMBOL",),
    ),
    RuleInfo(
        "PAD_NO_NET",
        "已连引脚对应的 PCB 焊盘无网络",
        "签核",
        why="原理图引脚已接入网络，但对应 PCB 焊盘为空网络，铺铜和布线无法与之连通。",
        fix_hint="同步原理图变更至 PCB，为该焊盘恢复正确的网络分配。",
        aliases=("NETCHECK_PAD_NO_NET",),
    ),
    RuleInfo(
        "PIN_FLOATING",
        "原理图引脚悬空且 PCB 焊盘未连通",
        "签核",
        why="未标注不连接的引脚既无原理图连线也无 PCB 网络，存在漏连风险。",
        fix_hint="确认该引脚是否应接入网络；确需悬空请在原理图中放置不连接标记。",
        aliases=("NETCHECK_PIN_FLOATING",),
    ),
    # Schematic layout readability lint (L001-L010)
    RuleInfo(
        "L001",
        "原理图符号重叠",
        "签核",
        why="两个器件符号相互遮挡会导致引脚连接关系难以辨认，评审时容易看错网络。",
        fix_hint="拉开重叠的原理图符号间距，保持清晰的引脚引出空间。",
    ),
    RuleInfo(
        "L002",
        "导线穿越器件符号本体",
        "签核",
        why="导线横穿符号内部容易让人误判该线与符号引脚相连，降低原理图可读性。",
        fix_hint="调整导线绕行路径，使其从符号外侧绕过。",
    ),
    RuleInfo(
        "L003",
        "网络标签与符号或文本重叠",
        "签核",
        why="网络标签被器件或文字遮挡后无法直接读出网络名，易引发核对失误。",
        fix_hint="平移网络标签或拉长引出短线，避开符号边框与其他文字。",
    ),
    RuleInfo(
        "L004",
        "原理图标注文本重叠",
        "签核",
        why="位号、器件值或注释相互叠字会造成打印和审图信息模糊。",
        fix_hint="调整位号和器件值文字的位置与对齐方式，消除文字重叠。",
    ),
    RuleInfo(
        "L005",
        "原理图图元超出图框边界",
        "签核",
        why="超出图框的器件或导线在导出 PDF 或打印时可能被裁切丢失。",
        fix_hint="将越界图元移回图框内部，或切换更大尺寸的原理图图幅。",
    ),
    RuleInfo(
        "L006",
        "原理图存在非正交斜线",
        "签核",
        why="非水平/垂直的斜向导线容易与其他引脚产生视觉错觉，影响版面整洁度。",
        fix_hint="将斜向导线改画为横平竖直的正交折线。",
    ),
    RuleInfo(
        "L007",
        "导线十字交叉连接歧义",
        "签核",
        why="四向十字交叉在缩放或打印后不易分辨是否电气相连，审图极易误判。",
        fix_hint="把四向十字交点拆分为两个错开的 T 形分支，避免十字直交。",
    ),
    RuleInfo(
        "L008",
        "网络标签方向或位置不规范",
        "签核",
        why="标签倒置、未贴合导线端点或偏离对齐基准会影响快速阅读网表意图。",
        fix_hint="统一网络标签朝向为正向水平，并将其锚点对准导线端点。",
    ),
    RuleInfo(
        "L009",
        "电源或地符号朝向不规范",
        "签核",
        why="电源符号朝下或地符号朝上违背通用读图习惯，容易在评审时看反极性。",
        fix_hint="按惯例将正电源符号朝上摆放、接地符号朝下摆放。",
    ),
    RuleInfo(
        "L010",
        "原理图局部过密或对齐失衡",
        "签核",
        why="器件堆挤或缺乏功能分区会显著增加原理图查错与维护成本。",
        fix_hint="按电源、主控、接口等功能模块分区排布，留出适度留白与对齐通道。",
    ),
)


_DFM_RULES: tuple[RuleInfo, ...] = (
    RuleInfo(
        "D001",
        "异网铜间距不足或同封装焊盘短路",
        "签核",
        unit="mm",
        limit_text="异网铜皮、走线与焊盘净距需满足工艺最小间距且不得重叠",
        why="异网铜距过小或同封装内异网焊盘重叠会在蚀刻或回流焊时发生桥连短路。",
        fix_hint="增大异网走线与焊盘间距，检查异常封装焊盘位置并重新铺铜。",
    ),
    RuleInfo(
        "D002",
        "走线宽度低于最小线宽",
        "签核",
        unit="mm",
        limit_text="所有走线宽度应不小于全局及分网络最小线宽要求",
        why="过细走线在蚀刻公差下易发生断线或局部电阻过大导致发热。",
        fix_hint="加宽偏细走线至工艺允许线宽以上，大电流网络按载流需求进一步加宽。",
    ),
    RuleInfo(
        "D003",
        "铜皮或走线距板边过近",
        "签核",
        unit="mm",
        limit_text="外层铜皮与走线距板框边缘应保留工艺安全净距",
        why="铜皮紧贴板边在铣边或 V 割分板时容易露铜毛刺，甚至切断表层走线。",
        fix_hint="将靠近板边的走线向内收缩，并调大铺铜对板边的内缩间距。",
    ),
    RuleInfo(
        "D004",
        "多焊盘网络未完全连通",
        "签核",
        limit_text="同一网络的所有焊盘应通过走线、过孔或已填充覆铜可靠连通",
        why="存在未连入网络的飞线焊盘或仅有空覆铜框未实际填充，会导致电路断路。",
        fix_hint="补齐未布通走线或打孔连接，并在重建铺铜后确认焊盘已被真实铜皮覆盖。",
    ),
    RuleInfo(
        "D005",
        "板框缺失或轮廓退化",
        "签核",
        limit_text="板框层应包含完整闭合且有效面积大于零的外轮廓",
        why="缺少闭合板框或外轮廓自交退化会导致板厂无法确定加工外形尺寸。",
        fix_hint="在板框层绘制连续闭合的板外形轮廓，清理重复或悬空边框线段。",
    ),
    RuleInfo(
        "D006",
        "声明地网缺少覆铜区域",
        "签核",
        limit_text="主参考地网络应布置连续完整的覆铜区域",
        why="缺少地平面覆铜会显著拉长信号回流路径，引起地弹噪声与电磁干扰恶化。",
        fix_hint="在对应信号层或内电层为地网络添加覆铜并执行重建铺铜。",
    ),
    RuleInfo(
        "D007",
        "焊盘未分配网络",
        "签核",
        limit_text="除定位孔与机械固定焊盘外，电气焊盘应分配明确网络",
        why="漏配网络的焊盘不会参与连通性检查，可能掩盖实际漏连。",
        fix_hint="核对器件引脚定义，为电气焊盘补齐网络或确认其为纯机械固定焊盘。",
    ),
    RuleInfo(
        "D008",
        "过孔孔径或外径超出工艺范围",
        "签核",
        unit="mm",
        limit_text="过孔钻孔直径与焊盘外径均应满足制板工艺上下限",
        why="过孔外径小于钻孔或尺寸超出常规钻咀范围会导致板厂拒单或加收特种工艺费。",
        fix_hint="将异常过孔调整为常规规格，确保外径大于钻孔并保留足够孔环。",
    ),
    RuleInfo(
        "D009",
        "金属化钻孔孔径过小",
        "签核",
        unit="mm",
        limit_text="常规金属化过孔钻孔直径应 ≥ 0.30 mm（12 mil）",
        why="过小钻孔会增加钻断刀和电镀空洞风险，且超出常规经济工艺能力。",
        fix_hint="将过小钻孔放大至 0.30 mm 及以上，或按板厂高密工艺能力重新评估。",
    ),
    RuleInfo(
        "D010",
        "过孔或焊盘孔环宽度不足",
        "签核",
        unit="mm",
        limit_text="单侧孔环宽度应 ≥ 0.10 mm（4 mil）",
        why="孔环过窄在钻孔对准偏移时容易破环甚至断铜，造成层间导通失效。",
        fix_hint="适当增大过孔或插件焊盘外径，或略微减小钻孔直径以留足孔环。",
    ),
    RuleInfo(
        "D011",
        "丝印文字压盖露铜焊盘",
        "签核",
        limit_text="顶底丝印文字与框线应避开露铜焊盘区域",
        why="油墨印在焊盘上会阻碍焊锡润湿导致虚焊，板厂自动裁切丝印后也会使字符残缺。",
        fix_hint="移动或缩小压在焊盘上的位号和丝印文字，使其落在阻焊绿油区域内。",
    ),
    RuleInfo(
        "D012",
        "同网走线存在锐角折弯",
        "签核",
        unit="°",
        limit_text="同网同层共享端点的走线夹角应 ≥ 45°",
        why="小于 45° 的尖锐拐角容易在蚀刻时积聚药水形成酸角腐蚀，导致线宽变细甚至开路。",
        fix_hint="将锐角拐点改为 45° 斜角或圆弧过渡，消除尖角结构。",
    ),
    RuleInfo(
        "D013",
        "封装体包围盒重叠",
        "签核",
        limit_text="同侧相邻器件的实体轮廓之间不应相互重叠",
        why="器件外形重叠在贴片和手工焊接时会发生物理顶撞，导致立碑、歪斜或无法贴装。",
        fix_hint="拉开重叠器件的摆放距离，或检查旋转角度与封装尺寸是否正确。",
    ),
    RuleInfo(
        "D014",
        "封装体超出板框边界",
        "签核",
        limit_text="非板边伸出型器件的封装体应位于有效板框范围以内",
        why="器件超出板边在拼板分板或装入外壳时易发生碰撞损坏。",
        fix_hint="将越界器件向板内平移，若是板边连接器请复核结构伸出余量。",
    ),
)


_ASSERTION_RULES: tuple[RuleInfo, ...] = (
    # Declarative placement & routing review (R001-R006, R101-R104)
    RuleInfo(
        "R001",
        "同行器件基线对齐超差",
        "签核",
        unit="mm",
        limit_text="声明同行排布的器件中心线偏差应在容差范围内",
        why="面板按键、指示灯或排针未对齐会影响结构开孔配合与装配一致性。",
        fix_hint="按声明基线坐标对齐该行器件的横坐标或纵坐标。",
    ),
    RuleInfo(
        "R002",
        "锁定器件位姿偏移超差",
        "签核",
        unit="mm",
        limit_text="锁定器件的坐标与旋转角度偏差应满足声明容差",
        why="定位孔、安装件或对插接口偏离结构基准会导致整机无法装壳或对插受阻。",
        fix_hint="将锁定器件精确归位到声明的坐标和旋转角度。",
    ),
    RuleInfo(
        "R003",
        "配套器件间距超出上限",
        "签核",
        unit="mm",
        limit_text="去耦电容、晶振或保护器件距目标引脚焊盘边缘距离不得超限",
        why="配套器件离主芯片引脚过远会增大寄生电感与走线阻抗，削弱滤波或保护效果。",
        fix_hint="将配套器件移近目标器件对应引脚，缩短焊盘边缘之间的最短距离。",
    ),
    RuleInfo(
        "R004",
        "板边器件内缩距离超限",
        "签核",
        unit="mm",
        limit_text="声明贴边器件距指定板边的距离不应超过最大内缩值",
        why="接口、按键或天线器件离指定板边过深会导致外壳插拔困难或按键按不到。",
        fix_hint="将器件向声明的板边方向移动，使其内缩距离满足结构要求。",
    ),
    RuleInfo(
        "R005",
        "声明规则引用了未知位号或网络",
        "签核",
        why="布局或布线核验配置中引用了当前板上不存在的器件位号或网络名，导致规则无法落位。",
        fix_hint="核对配置文件中的位号和网络拼写，与当前工程保持一致。",
    ),
    RuleInfo(
        "R006",
        "同行器件等间距分布超差",
        "签核",
        unit="mm",
        limit_text="声明等距排布的相邻器件中心距偏差应在容差范围内",
        why="等距阵列器件步距不均会造成外壳面板开窗错位或视觉排列参差。",
        fix_hint="按声明步距均匀重排该行器件的中心坐标。",
    ),
    RuleInfo(
        "R101",
        "差分对走线长度偏斜超限",
        "签核",
        unit="mm",
        limit_text="差分对正负两根线的长度差应不超过声明偏斜上限",
        why="差分对内长度偏斜过大会将差模信号转化为共模噪声，降低眼图裕量并增加辐射。",
        fix_hint="在较短一根差分线上就近补充等长绕线，缩小正负线长度差。",
    ),
    RuleInfo(
        "R102",
        "等长组走线长度偏差超限",
        "签核",
        unit="mm",
        limit_text="等长组内最长线与最短线之差应不超过声明容差",
        why="并行总线或时钟与数据线长度偏差过大会缩小建立与保持时间裕量，导致采样误码。",
        fix_hint="对组内较短走线补充蛇形绕线，使整组走线长度落在目标区间内。",
    ),
    RuleInfo(
        "R103",
        "等长组存在缺失或未布通走线",
        "签核",
        why="声明的等长组中有网络尚未布线或未找到铜走线，无法验证长度匹配。",
        fix_hint="完成等长组内全部网络的走线连接后重新核验。",
    ),
    RuleInfo(
        "R104",
        "差分对存在单端或未布通走线",
        "签核",
        why="差分对中至少一侧缺少走线，无法核验对内长度偏斜。",
        fix_hint="补全差分对正负两根线的布线后再运行核验，并结合阻抗分析复核耦合。",
    ),
    # Electrical design intent (I001-I008)
    RuleInfo(
        "I001",
        "极性器件反接（正极接地或负极接正电源）",
        "签核",
        limit_text="非钳位型极性器件的正极引脚不应接参考地网络，负极引脚不应接正电源轨",
        why="电解电容、钽电容或二极管正极误接地或负极误接正电源轨会在上电后反向击穿、发热甚至爆裂。",
        fix_hint="核对器件极性方向并调换正负极连接；若是并联钳位保护管请在设计意图中标明 shunt 角色。",
    ),
    RuleInfo(
        "I002",
        "供电轨缺少对地去耦电容",
        "签核",
        limit_text="声明的每个供电轨应至少配置一颗跨接至参考地的去耦电容",
        why="供电轨缺少去耦电容会在负载瞬态跳变时引起电压跌落与高频电源噪声。",
        fix_hint="在对应电源轨与参考地之间补充合适容值的去耦电容并就近布局。",
    ),
    RuleInfo(
        "I003",
        "声明差分对缺失或引脚数不平衡",
        "签核",
        limit_text="差分对正负网络均应存在且连接对称的引脚数",
        why="差分对一侧漏接、命名不一致或负载不对称会破坏差分平衡导致通信失败。",
        fix_hint="核对差分对正负网络的命名和两端连接引脚，补齐缺失连接。",
    ),
    RuleInfo(
        "I004",
        "器件参数值超出声明范围",
        "签核",
        limit_text="关键阻容器件的标称值应落在设计意图声明的上下限内",
        why="阻容参数选错会改变滤波截止频率、限流值或上拉强度，引起电路工作异常。",
        fix_hint="核对器件原理图参数值，将其替换为声明范围内的合适阻值或容值。",
    ),
    RuleInfo(
        "I005",
        "分压电阻比例或反馈电压超差",
        "签核",
        limit_text="分压上下臂拓扑、分压比及推算输出电压均应满足声明容差",
        why="反馈分压电阻接错网络或阻值偏差过大会导致电源输出电压偏离目标，甚至烧毁后级芯片。",
        fix_hint="核对上下分压电阻所接网络与标称阻值，按基准电压重新核算目标输出电压。",
    ),
    RuleInfo(
        "I006",
        "差分对布线需复核阻抗与耦合",
        "信号",
        why="网表层已确认差分对存在，但线宽线距阻抗、并行耦合与参考回流仍需版图物理场复核。",
        fix_hint="在完成布线后运行阻抗与差分扫描，确认差分阻抗与等长耦合满足接口要求。",
    ),
    RuleInfo(
        "I007",
        "多脚芯片内联符号缺少引脚来源说明",
        "签核",
        why="自定义内联多脚芯片若未登记数据手册引脚来源，极易出现引脚编号错位风险。",
        fix_hint="核对原厂数据手册引脚定义，并在设计说明中补充引脚核对来源记录。",
    ),
    RuleInfo(
        "I008",
        "器件缺失、角色引脚悬空或绑定冲突",
        "签核",
        why="声明了角色绑定的关键芯片未出现在网表中、对应角色引脚悬空未连接、必填角色缺失，或实际引脚网络与声明冲突。",
        fix_hint="确认器件已正确纳入网表，补全悬空引脚连线与必填角色配置，并消除冲突的引脚网络映射。",
    ),
)


_PADCHECK_RULES: tuple[RuleInfo, ...] = (
    RuleInfo(
        "PADCHECK_SAME_NET_OVERLAP",
        "不同器件同网焊盘重叠",
        "签核",
        unit="mm",
        limit_text="不同器件的同网焊盘铜皮不得重叠",
        why="两个独立器件的焊盘即便属于同一网络，铜皮重叠也会导致贴片互相顶撞、立碑或锡膏桥连。",
        fix_hint="拉开相邻器件间距，使不同器件的焊盘多边形完全分离。",
        aliases=("SAME_NET_OVERLAP",),
    ),
    RuleInfo(
        "PADCHECK_SAME_NET_GAP",
        "不同器件同网焊盘间距过小",
        "签核",
        unit="mm",
        warn_limit=0.10,
        limit_text="不同器件同网焊盘边缘净距建议 ≥ 0.10 mm",
        why="相邻器件同网焊盘靠得过近在回流焊时容易连锡拉偏小封装器件。",
        fix_hint="适当增大两个器件之间的摆放间隙，为钢网开孔和焊盘留出工艺余量。",
        aliases=("SAME_NET_GAP",),
    ),
    RuleInfo(
        "PADCHECK_SHORT",
        "异网焊盘重叠或间距不足",
        "签核",
        unit="mm",
        warn_limit=0.20,
        error_limit=0.15,
        limit_text="异网焊盘边缘净距 < 0.15 mm 为严重，< 0.20 mm 为警告",
        why="不同网络焊盘重叠或间距不足会在制板蚀刻或焊接过程中直接造成电气短路。",
        fix_hint="移开冲突器件或优化封装焊盘尺寸，确保异网焊盘净距大于安全下限。",
        aliases=("SHORT",),
    ),
    RuleInfo(
        "PADCHECK_PAD_VIA",
        "过孔铜环与异网焊盘冲突",
        "签核",
        unit="mm",
        error_limit=0.15,
        limit_text="过孔焊环与异网焊盘边缘净距应 ≥ 0.15 mm",
        why="过孔铜环侵入或紧贴异网焊盘容易引发短路或焊接桥连。",
        fix_hint="将过孔移离异网焊盘并留出充足安全净距。",
        aliases=("PAD_VIA",),
    ),
    RuleInfo(
        "PADCHECK_HOLE_PAD",
        "钻孔切入或过近异网铜皮",
        "签核",
        unit="mm",
        error_limit=0.20,
        limit_text="钻孔孔壁距异网焊盘或铜皮应 ≥ 0.20 mm",
        why="钻孔机械偏移时可能直接钻破异网铜皮或通过孔壁金属化造成层间短路。",
        fix_hint="移开钻孔或避让异网铜皮，保证孔壁到异网铜的安全距离。",
        aliases=("HOLE_PAD",),
    ),
    RuleInfo(
        "PADCHECK_HOLE_HOLE",
        "相邻钻孔孔壁间距过小",
        "签核",
        unit="mm",
        error_limit=0.30,
        limit_text="相邻钻孔孔壁净距应 ≥ 0.30 mm",
        why="两孔靠得过近在钻孔时容易打穿孔壁、崩边断刀，且存在内部铜丝迁移风险。",
        fix_hint="拉开相邻过孔或安装孔中心距，满足最小孔壁间距要求。",
        aliases=("HOLE_HOLE",),
    ),
    RuleInfo(
        "PADCHECK_MASK_MERGE",
        "相邻焊盘阻焊开窗合并",
        "签核",
        unit="mm",
        limit_text="异网焊盘或开窗过孔的阻焊开窗不应合并连通",
        why="阻焊开窗合并后中间没有绿油阻挡，回流焊时极易发生锡珠桥连短路。",
        fix_hint="增大焊盘间距、将附近过孔设为盖油，或收窄阻焊单边扩展值。",
        aliases=("MASK_MERGE",),
    ),
    RuleInfo(
        "PADCHECK_MASK_DAM",
        "阻焊绿油桥宽度不足",
        "签核",
        unit="mm",
        warn_limit=0.10,
        limit_text="相邻开窗之间的绿油桥宽度应 ≥ 0.10 mm",
        why="绿油桥过窄在显影冲洗时容易脱落塌陷，失去防连锡隔离作用。",
        fix_hint="适当缩小阻焊扩展或略微加大焊盘间距，确保绿油桥达到工艺成型下限。",
        aliases=("MASK_DAM",),
    ),
    RuleInfo(
        "PADCHECK_BODY",
        "器件本体下方存在异件露铜",
        "签核",
        limit_text="器件实体轮廓下方不应压盖其他器件的露铜焊盘或开窗过孔",
        why="金属外壳、屏蔽罩或器件底部贴近其他露铜焊盘或开窗过孔时，容易磨破绝缘引发短路。",
        fix_hint="将器件本体下方的开窗过孔改为盖油，或将露铜焊盘移出器件实体投影区。",
        aliases=("BODY",),
    ),
    RuleInfo(
        "PADCHECK_EDGE",
        "焊盘距板框边缘过近或越界",
        "签核",
        unit="mm",
        warn_limit=0.20,
        error_limit=0.10,
        limit_text="焊盘距外板框边缘 < 0.10 mm 为严重，< 0.20 mm 为警告",
        why="焊盘紧贴或超出外板框在分板切割时会被切损剥离，导致焊盘脱落。",
        fix_hint="将靠近板边的器件向板内移动，使焊盘距外轮廓保持安全距离。",
        aliases=("EDGE",),
    ),
    RuleInfo(
        "PADCHECK_HOLE_EDGE",
        "钻孔距板框边缘过近",
        "签核",
        unit="mm",
        warn_limit=0.20,
        error_limit=0.10,
        limit_text="钻孔孔壁距板框边缘应保留足够基材强度余量",
        why="钻孔离板边太近在铣边或受力时容易导致板边基材开裂或破孔。",
        fix_hint="将过孔或插件孔向板内平移，远离外板框及开槽边缘。",
        aliases=("HOLE_EDGE",),
    ),
    RuleInfo(
        "PADCHECK_CUTOUT",
        "焊盘或钻孔落入板内挖槽区",
        "签核",
        unit="mm",
        limit_text="焊盘与钻孔不得落入板内挖槽或距挖槽边缘过近",
        why="内部挖槽区域在制板时会被铣空，落入槽内或紧贴槽边的焊盘将被直接切掉。",
        fix_hint="将干涉器件、焊盘或过孔移出内部挖槽范围并留出工艺净距。",
        aliases=("CUTOUT",),
    ),
    RuleInfo(
        "PADCHECK_TRACK_CLEAR",
        "异网走线真多边形净距不足",
        "签核",
        unit="mm",
        warn_limit=0.20,
        error_limit=0.1524,
        limit_text="异网走线净距 < 0.1524 mm（6 mil）为严重，< 0.20 mm 为警告",
        why="异网走线间距不足会在蚀刻偏差下出现毛刺桥连，降低耐压与绝缘可靠性。",
        fix_hint="推挤或重布冲突走线，拉大异网走线边缘间距。",
        aliases=("TRACK_CLEAR",),
    ),
    RuleInfo(
        "PADCHECK_INTRA",
        "同器件相邻焊盘间距过小",
        "签核",
        unit="mm",
        warn_limit=0.127,
        error_limit=0.0762,
        limit_text="同器件焊盘边缘净距 < 3 mil 为严重，< 5 mil 为警告",
        why="同封装内部焊盘间距过小会超出常规制程与贴片防桥连能力，易引发细间距连锡。",
        fix_hint="核对器件封装库尺寸是否符合原厂推荐焊盘，必要时适当收窄焊盘宽度。",
        aliases=("INTRA",),
    ),
)


_COLLISION3D_RULES: tuple[RuleInfo, ...] = (
    RuleInfo(
        "COLLISION3D_INTERSECTION",
        "三维器件实体穿透干涉",
        "签核",
        unit="mm³",
        error_limit=0.001,
        limit_text="相邻器件三维实体共享体积 > 0.001 mm³ 为严重干涉",
        why="二维投影看似不重叠的高大器件（如电解电容、连接器、屏蔽罩）在三维空间发生穿透，实板无法装配。",
        fix_hint="在 PCB 上拉开干涉器件间距、调整器件朝向，或更换更低矮的替代封装。",
        aliases=("INTERSECTION",),
    ),
    RuleInfo(
        "COLLISION3D_TOUCH",
        "三维器件实体贴合接触",
        "签核",
        unit="mm³",
        limit_text="相邻器件三维实体表面应保留装配间隙，避免零间隙硬贴合",
        why="器件外形零间隙贴合在考虑贴片位置公差与器件本体公差后极易演变为装配顶撞。",
        fix_hint="将接触器件微调拉开至少 0.2 mm 以上，留出贴片与公差装配间隙。",
        aliases=("TOUCH",),
    ),
    RuleInfo(
        "COLLISION3D_NO_3D_MODEL",
        "器件缺少三维模型实体",
        "签核",
        limit_text="参与三维核验的器件应绑定并成功导出三维封装模型",
        why="缺少三维模型的器件无法参与空间碰撞计算，三维签核覆盖率不足可能漏检实际干涉。",
        fix_hint="为该器件封装绑定准确的三维模型后重新导出网格；若为裸焊盘或测试点可保持豁免。",
        aliases=("NO_3D_MODEL",),
    ),
    RuleInfo(
        "COLLISION3D_HEIGHT",
        "器件三维模型浮空或陷入板内",
        "签核",
        unit="mm",
        limit_text="器件底面距板面高度应在 -0.05 mm 至 +0.80 mm 合理范围内",
        why="模型 Z 轴偏移错误会导致器件悬空或穿透 PCB 板体，使三维碰撞与限高判断失真。",
        fix_hint="在封装属性中修正该器件三维模型的 Z 轴高度偏移与旋转变换参数。",
        aliases=("HEIGHT",),
    ),
    RuleInfo(
        "COLLISION3D_OUT_OF_BOARD",
        "三维器件实体超出板框范围",
        "签核",
        unit="mm",
        limit_text="非板边伸出件的三维本体投影应位于 PCB 板体范围内",
        why="器件顶部或悬挑部分伸出板外在装壳、拼板或运输中容易发生机械撞击。",
        fix_hint="确认该器件是否允许悬出板边；否则将其向板内移动至板框投影范围以内。",
        aliases=("OUT_OF_BOARD",),
    ),
    RuleInfo(
        "COLLISION3D_UNMAPPED",
        "三维网格存在未归属位号的实体",
        "签核",
        limit_text="导出的三维网格连通实体应能准确归属到板体或具体器件位号",
        why="无法匹配位号的独立三维实体可能导致对应器件的碰撞与高度信息缺失。",
        fix_hint="检查三维模型原点偏移是否过大，确保模型与封装焊盘中心对齐。",
        aliases=("UNMAPPED",),
    ),
)


RULES: dict[str, RuleInfo] = {
    r.code: r
    for r in (
        *_PHYSICS_RULES,
        *_LAYOUT_RULES,
        *_SIGNOFF_RULES,
        *_ELECTRICAL_RULES,
        *_DFM_RULES,
        *_ASSERTION_RULES,
        *_PADCHECK_RULES,
        *_COLLISION3D_RULES,
    )
}

_ALIASES: dict[str, str] = {
    alias.upper(): rule.code for rule in RULES.values() for alias in rule.aliases
}

# Finding ``category`` (physics panel) -> default rule code.
CATEGORY_RULE_CODES: dict[str, str] = {
    "ir_drop": "PHY_IR_DROP",
    "via": "PHY_VIA_LOAD",
    "thermal": "PHY_TEMP",
    "return_path": "SI_SPLIT_CROSSING",
}

RETURN_PATH_KIND_RULE_CODES: dict[str, str] = {
    "split_crossing": "SI_SPLIT_CROSSING",
    "antipad_void": "SI_ANTIPAD_VOID",
    "layer_transition": "SI_MISSING_STITCH",
}


def get_rule(code: str | None) -> RuleInfo | None:
    """Return rule metadata for ``code`` (case-insensitive, aliases accepted)."""
    if not code:
        return None
    key = str(code).strip().upper()
    rule = RULES.get(key)
    if rule is not None:
        return rule
    canonical = _ALIASES.get(key)
    return RULES.get(canonical) if canonical else None


def rule_name(code: str | None, default: str = "检查项") -> str:
    rule = get_rule(code)
    return rule.name if rule is not None else default


def rule_why(code: str | None) -> str:
    rule = get_rule(code)
    return rule.why if rule is not None else ""


def rule_limit_text(
    code: str | None,
    *,
    thresholds: RuleThresholds | None = None,
    layout_limits: Mapping[str, LayoutLimit] | None = None,
) -> str:
    rule = get_rule(code)
    if rule is None:
        return ""
    if thresholds is not None:
        if rule.code == "PHY_IR_DROP":
            return (
                f"压降占电源电压 ≥{thresholds.drop_error_pct:g}% 为严重，"
                f"{thresholds.drop_warn_pct:g}%–{thresholds.drop_error_pct:g}% 为警告"
            )
        if rule.code == "PHY_CURRENT_DENSITY":
            return (
                f"≥{thresholds.j_error_a_mm2:g} A/mm² 为严重，"
                f"{thresholds.j_warn_a_mm2:g}–{thresholds.j_error_a_mm2:g} A/mm² 为警告"
            )
        if rule.code == "PHY_VIA_LOAD":
            return (
                f"超过单孔安全电流（负载率 ≥{thresholds.via_error_util_pct:g}%）为严重，"
                f"≥{thresholds.via_warn_util_pct:g}% 为警告"
            )
        if rule.code == "PHY_TEMP":
            return (
                f"最高温度 ≥{thresholds.temp_error_c:g} °C 或温升 "
                f"≥{thresholds.temp_rise_error_c:g} K 为严重，"
                f"≥{thresholds.temp_warn_c:g} °C 或温升 "
                f"≥{thresholds.temp_rise_warn_c:g} K 为警告"
            )
        if rule.code == "GND_NOISE_BOUNCE":
            return (
                f"模拟敏感端 ≥{thresholds.gnd_noise_analog_error_mv:g} mV 为严重，"
                f"≥{thresholds.gnd_noise_analog_warn_mv:g} mV 为警告"
                f"（数字端 {thresholds.gnd_noise_digital_warn_mv:g} / "
                f"{thresholds.gnd_noise_digital_error_mv:g} mV）"
            )
    if layout_limits is not None and rule.code in layout_limits:
        base_limit = LAYOUT_LIMITS.get(rule.code)
        eff_limit = layout_limits[rule.code]
        if base_limit is not None and base_limit.label in rule.limit_text:
            return rule.limit_text.replace(base_limit.label, eff_limit.label, 1)
    return rule.limit_text


_SORTED_RULE_CODES: tuple[str, ...] = tuple(sorted(RULES))
_BASE_RULE_DICTS: tuple[dict[str, Any], ...] = tuple(
    RULES[code].to_dict() for code in _SORTED_RULE_CODES
)
_SORTED_ALIASES_DICT: dict[str, str] = dict(sorted(_ALIASES.items()))
_THRESHOLD_RULE_CODES: frozenset[str] = frozenset(
    {"PHY_IR_DROP", "PHY_CURRENT_DENSITY", "PHY_VIA_LOAD", "PHY_TEMP", "GND_NOISE_BOUNCE"}
)


def rule_catalog_as_dict(
    *,
    thresholds: RuleThresholds | None = None,
    layout_limits: Mapping[str, LayoutLimit] | None = None,
) -> dict[str, Any]:
    """Serializable catalog for the panel (served with ``/api/v1/metrics/catalog``)."""
    if thresholds is None and get_ota_domain("numeric_rules").get("rule_thresholds"):
        thresholds = RuleThresholds.from_overrides(None)
    rows: list[dict[str, Any]] = []
    has_overrides = thresholds is not None or layout_limits is not None
    for code, base_row in zip(_SORTED_RULE_CODES, _BASE_RULE_DICTS, strict=True):
        row = dict(base_row)
        row["aliases"] = list(base_row["aliases"])
        if has_overrides and (
            (thresholds is not None and code in _THRESHOLD_RULE_CODES)
            or (layout_limits is not None and code in layout_limits)
        ):
            row["limit_text"] = rule_limit_text(
                code, thresholds=thresholds, layout_limits=layout_limits
            )
            if thresholds is not None:
                if code == "PHY_IR_DROP":
                    row["warn_limit"] = thresholds.drop_warn_pct
                    row["error_limit"] = thresholds.drop_error_pct
                elif code == "PHY_CURRENT_DENSITY":
                    row["warn_limit"] = thresholds.j_warn_a_mm2
                    row["error_limit"] = thresholds.j_error_a_mm2
                elif code == "PHY_VIA_LOAD":
                    row["warn_limit"] = thresholds.via_warn_util_pct
                    row["error_limit"] = thresholds.via_error_util_pct
                elif code == "PHY_TEMP":
                    row["warn_limit"] = thresholds.temp_warn_c
                    row["error_limit"] = thresholds.temp_error_c
                elif code == "GND_NOISE_BOUNCE":
                    row["warn_limit"] = thresholds.gnd_noise_analog_warn_mv
                    row["error_limit"] = thresholds.gnd_noise_analog_error_mv
            if layout_limits is not None and code in layout_limits:
                row["warn_limit"] = layout_limits[code].value
        rows.append(row)
    return {
        "rules": rows,
        "aliases": dict(_SORTED_ALIASES_DICT),
    }


def rule_catalog_grouped(
    *,
    thresholds: RuleThresholds | None = None,
    layout_limits: Mapping[str, LayoutLimit] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Return catalog rules grouped by domain (``物理``, ``信号``, ``签核``)."""
    catalog = rule_catalog_as_dict(thresholds=thresholds, layout_limits=layout_limits)
    grouped: dict[str, list[dict[str, Any]]] = {"物理": [], "信号": [], "签核": []}
    for row in catalog["rules"]:
        grouped.setdefault(str(row.get("group") or "签核"), []).append(row)
    return grouped


def summarize_findings_by_group(
    findings: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
) -> dict[str, dict[str, int]]:
    """Aggregate arbitrary finding dicts by catalog group and severity (tolerates unknown keys)."""
    summary: dict[str, dict[str, int]] = {}
    for item in findings:
        if not isinstance(item, Mapping):
            continue
        code = item.get("rule_code") or item.get("rule_id") or item.get("code")
        rule = get_rule(str(code)) if code else None
        group = rule.group if rule is not None else "其他"
        bucket = summary.setdefault(group, {"total": 0, "error": 0, "warn": 0, "ok": 0})
        bucket["total"] += 1
        sev = str(item.get("severity_level") or item.get("severity") or "").strip().lower()
        if sev in {"error", "critical", "high", "fail"}:
            bucket["error"] += 1
        elif sev in {"warn", "warning", "medium"}:
            bucket["warn"] += 1
        else:
            bucket["ok"] += 1
    return summary


__all__ = [
    "CATEGORY_RULE_CODES",
    "CURRENT_DENSITY_ERROR_A_MM2",
    "CURRENT_DENSITY_WARN_A_MM2",
    "GND_NOISE_ANALOG_ERROR_MV",
    "GND_NOISE_ANALOG_WARN_MV",
    "GND_NOISE_DIGITAL_ERROR_MV",
    "GND_NOISE_DIGITAL_WARN_MV",
    "IR_DROP_ERROR_PCT",
    "IR_DROP_WARN_PCT",
    "MIN_THERMAL_VIA_RISE_C",
    "RETURN_PATH_ERROR_SCORE",
    "RETURN_PATH_KIND_RULE_CODES",
    "RULES",
    "RuleInfo",
    "RuleThresholds",
    "TEMP_ERROR_C",
    "TEMP_RISE_ERROR_C",
    "TEMP_RISE_WARN_C",
    "TEMP_WARN_C",
    "VIA_LOAD_ERROR_PCT",
    "VIA_LOAD_WARN_PCT",
    "VIA_TARGET_TEMP_RISE_C",
    "get_rule",
    "rule_catalog_as_dict",
    "rule_catalog_grouped",
    "rule_limit_text",
    "rule_name",
    "rule_why",
    "summarize_findings_by_group",
]

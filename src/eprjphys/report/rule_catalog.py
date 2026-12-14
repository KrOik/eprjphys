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

from dataclasses import asdict, dataclass, field
from typing import Any

from eprjphys.core.layout_limits import LAYOUT_LIMITS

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
GND_NOISE_ANALOG_WARN_MV: float = 10.0
GND_NOISE_ANALOG_ERROR_MV: float = 25.0
GND_NOISE_DIGITAL_WARN_MV: float = 30.0
GND_NOISE_DIGITAL_ERROR_MV: float = 60.0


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
            f"最高温度 ≥{TEMP_ERROR_C:g} °C 或温升 ≥{TEMP_RISE_ERROR_C:g} °C 为严重，"
            f"≥{TEMP_WARN_C:g} °C 或温升 ≥{TEMP_RISE_WARN_C:g} °C 为警告"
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
    RuleInfo("CI_CONFIG_ERROR", "检查配置错误", "签核",
             why="签核配置、目标或板文件路径有误，检查无法运行。",
             fix_hint="在签核空间重新选择检查方案，或检查工程设置里的板文件。"),
    RuleInfo("INTEGRITY_SOURCE_MUTATED", "板文件在检查中被修改", "签核",
             why="检查过程中板文件发生了变化，结果不可信。",
             fix_hint="保存设计后重新运行签核。"),
    RuleInfo("INTEGRITY_PARSE_ERROR", "板文件无法解析", "签核",
             why="板文件损坏或格式不受支持，无法进行任何检查。",
             fix_hint="在嘉立创 EDA 中重新保存或导出板文件后再试。"),
    RuleInfo("INTEGRITY_PARSE_WARNING", "板文件解析提示", "签核",
             why="部分图元没有被识别，相关区域的结果可能不完整。",
             fix_hint="查看解析告警，确认被忽略的对象不影响电源和高速网络。"),
    RuleInfo("BOM_DUPLICATE_REFDES", "位号重复", "签核",
             why="多个器件使用同一个位号，贴片和采购时会混淆。",
             fix_hint="在嘉立创 EDA 中重新编号器件位号。"),
    RuleInfo("BOM_REQUIRED_FIELD", "BOM 字段缺失", "签核",
             why="缺少料号等必填信息，采购和贴片无法进行。",
             fix_hint="在器件属性中补全缺失字段。"),
    RuleInfo("BOM_DISALLOWED_DNP_NET", "不贴器件接在关键网络", "签核",
             why="标记为不贴的器件连接在必须工作的网络上，可能导致电路不完整。",
             fix_hint="确认该器件是否需要贴装，或调整受保护网络清单。"),
    RuleInfo("GATE_MAX_CRITICAL_ECN", "关键改动过多", "签核",
             why="与对比版本相比，关键改动数量超过了允许值，需要重新评审。",
             fix_hint="在审查空间逐条核对关键改动，必要时拆分成多次提交。"),
    RuleInfo("GATE_MAX_HIGH_ECN", "重要改动过多", "签核",
             why="与对比版本相比，重要改动数量超过了允许值。",
             fix_hint="在审查空间逐条核对重要改动。"),
    RuleInfo("GATE_MAX_IR_DROP_MV", "电源压降超出预算", "签核", unit="mV",
             why="电源压降超过了签核方案中设定的上限。",
             fix_hint="回到物理空间查看压降最大的位置，按建议加宽走线或补过孔。",
             aliases=("PHY_IR_DROP_MAX", "GATE_IR_DROP_MAX")),
    RuleInfo("GATE_IR_DROP_REGRESSION_MV", "电源压降变差", "签核", unit="mV",
             why="与对比版本相比，压降增加超过了允许值，说明这次改动让供电变差了。",
             fix_hint="在审查空间查看哪些电源走线被改窄或删除。"),
    RuleInfo("GATE_IR_DROP_REGRESSION_PCT", "电源压降变差", "签核", unit="%",
             why="与对比版本相比，压降增加比例超过了允许值。",
             fix_hint="在审查空间查看哪些电源走线被改窄或删除。"),
    RuleInfo("GATE_RETURN_SPLIT_INCREASE", "跨分割问题增加", "签核",
             why="与对比版本相比，高速线跨地平面缝隙的地方变多了。",
             fix_hint="在物理空间的「地平面跨分割」中定位新增的问题。"),
    RuleInfo("GATE_MAX_IMPEDANCE_VIOLATIONS", "阻抗问题过多", "签核",
             why="阻抗不合格的高速线数量超过了允许值。",
             fix_hint="在物理空间的「阻抗与差分」中按建议调整线宽或线距。"),
    RuleInfo("GATE_MAX_TEMP_RISE_C", "温升超出预算", "签核", unit="°C",
             why="电源网络最高温升超过了签核方案设定的上限。",
             fix_hint="在物理空间打开温度视图，扩大发热区域铺铜并加散热过孔。"),
    RuleInfo("CONSTRAINT_BOARD_SIZE_WIDTH", "板宽超限", "签核", unit="mm",
             why="板子宽度超过了约束中允许的最大值，可能装不进外壳。",
             fix_hint="缩小板框，或与结构工程师确认尺寸约束。"),
    RuleInfo("CONSTRAINT_BOARD_SIZE_HEIGHT", "板高超限", "签核", unit="mm",
             why="板子高度超过了约束中允许的最大值，可能装不进外壳。",
             fix_hint="缩小板框，或与结构工程师确认尺寸约束。"),
    RuleInfo("CONSTRAINT_EDGE_CLEARANCE", "离板边太近", "签核", unit="mm",
             why="铜皮或器件离板边太近，分板时可能被切到。",
             fix_hint="把靠近板边的对象向内移动到约束距离以内。"),
    RuleInfo("CONSTRAINT_MIN_TRACE_WIDTH", "走线过细", "签核", unit="mm",
             why="走线宽度低于约束中的最小线宽，可能超出工厂工艺能力或载流不足。",
             fix_hint="把这段走线加宽到最小线宽以上。",
             aliases=("DRC_MIN_TRACE_WIDTH",)),
    RuleInfo("CONSTRAINT_MIN_VIA_COUNT", "过孔数量不足", "签核",
             why="该网络的过孔数量少于约束要求，载流或散热可能不足。",
             fix_hint="在该网络上补充过孔。"),
    RuleInfo("CONSTRAINT_KEEPOUT_OVERLAP", "进入禁止区域", "签核",
             why="铜皮或走线进入了禁止布线区域。",
             fix_hint="把相关对象移出禁止区域。"),
    RuleInfo("CONSTRAINT_REQUIRED_BOM_FIELD", "BOM 字段缺失", "签核",
             why="缺少约束要求的 BOM 字段。",
             fix_hint="在器件属性中补全缺失字段。"),
    RuleInfo("CONSTRAINT_DISALLOWED_DNP_NET", "不贴器件接在禁止网络", "签核",
             why="标记为不贴的器件连接在不允许的网络上。",
             fix_hint="确认该器件是否需要贴装，或调整约束。"),
    RuleInfo("WAIVER_EXPIRED", "豁免已过期", "签核",
             why="之前批准的豁免已经过期，相关问题重新计为未通过。",
             fix_hint="修复对应问题，或重新申请豁免。"),
    RuleInfo("NATIVE_DRC_VIOLATION", "DRC 违规", "签核",
             why="嘉立创 EDA 自带的设计规则检查发现了违规。",
             fix_hint="在嘉立创 EDA 中打开 DRC 面板逐条处理。"),
)


RULES: dict[str, RuleInfo] = {
    r.code: r for r in (*_PHYSICS_RULES, *_LAYOUT_RULES, *_SIGNOFF_RULES)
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
    if key in RULES:
        return RULES[key]
    canonical = _ALIASES.get(key) or _ALIASES.get(str(code).strip().lower().upper())
    return RULES.get(canonical) if canonical else None


def rule_name(code: str | None, default: str = "检查项") -> str:
    rule = get_rule(code)
    return rule.name if rule is not None else default


def rule_why(code: str | None) -> str:
    rule = get_rule(code)
    return rule.why if rule is not None else ""


def rule_limit_text(code: str | None) -> str:
    rule = get_rule(code)
    return rule.limit_text if rule is not None else ""


def rule_catalog_as_dict() -> dict[str, Any]:
    """Serializable catalog for the panel (served with ``/api/v1/metrics/catalog``)."""
    return {
        "rules": [RULES[code].to_dict() for code in sorted(RULES)],
        "aliases": dict(sorted(_ALIASES.items())),
    }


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
    "RETURN_PATH_ERROR_SCORE",
    "RETURN_PATH_KIND_RULE_CODES",
    "RULES",
    "RuleInfo",
    "TEMP_ERROR_C",
    "TEMP_RISE_ERROR_C",
    "TEMP_RISE_WARN_C",
    "TEMP_WARN_C",
    "VIA_LOAD_ERROR_PCT",
    "VIA_LOAD_WARN_PCT",
    "get_rule",
    "rule_catalog_as_dict",
    "rule_limit_text",
    "rule_name",
    "rule_why",
]

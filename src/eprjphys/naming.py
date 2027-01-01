"""Canonical CLI/MCP vocabulary and intent search. See skills/eprjphys/tool-contract.md."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

PREFIX: str = "eprjphys"
STANDARD_PROFILE = "standard"
PCB_PROFILE = "pcb-probes"
PCB_MCP_PATH = f"/mcp/{PCB_PROFILE}"

Surface = Literal["cli", "mcp"]

DOMAINS: Mapping[str, str] = MappingProxyType(
    {
        "workbench": "Live EDA panels, PCB sync, DRC, routing and workspace commits",
        "board": "Board structure, local geometry and two-revision physics contrast",
        "vcs": "Hardware revision store (content-addressed VCS)",
        "engine": "Local engine runtime metrics",
        "ci": "Hardware CI signoff",
        "watermark": "Implicit blind watermark weaving and verification",
        "intent": "power-intent.yaml drafting and editing",
        "kit": "Tool self-information and self-checks",
        "plan": "Declarative DAG design plans",
        "power": "Power integrity / electro-thermal analysis",
        "patch": "PCB patches, route planning, length matching and what-if comparisons",
        "signal": "Signal integrity, impedance, crosstalk, waveforms and ground return",
        "telemetry": "Zero-PII usage telemetry, privacy settings, and export",
        "unsafe": "Opt-in raw escape hatches (hidden by default)",
    }
)

CANONICAL_TOOLSETS: Mapping[str, str] = MappingProxyType(
    {
        "core": "Tool discovery, session management and bounded result reads.",
        "patch_write": "Apply authorized copper or stitching changes to a saved PCB.",
        **DOMAINS,
    }
)

CLI_TRANSPORT_COMMANDS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "mcp": ("stdio", "standalone", "serve-http"),
        "daemon": ("run", "start", "stop", "status", "drain"),
    }
)

# Extension-only domain (GUI panel); not part of the CLI/MCP domain table.
EXTENSION_ONLY_DOMAINS: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class CommandName:
    domain: str
    action: str
    surfaces: frozenset[Surface]
    summary: str
    keywords: tuple[str, ...] = ()
    study: str | None = None
    priority: int = 50
    toolset: str | None = None

    @property
    def canonical_toolset(self) -> str:
        return self.toolset or self.domain

    @property
    def cli_path(self) -> tuple[str, str]:
        return (self.domain, self.action)

    @property
    def cli(self) -> str:
        return f"{PREFIX} {self.domain} {self.action}"

    @property
    def mcp(self) -> str:
        return mcp_name(self.domain, self.action)

    @property
    def on_cli(self) -> bool:
        return "cli" in self.surfaces

    @property
    def on_mcp(self) -> bool:
        return "mcp" in self.surfaces


_CLI = frozenset({"cli"})
_MCP = frozenset({"mcp"})
_BOTH = frozenset({"cli", "mcp"})


def mcp_name(domain: str, action: str) -> str:
    return f"{PREFIX}_{domain}_{action.replace('-', '_')}"


def extension_id(domain: str, action: str) -> str:
    return PREFIX + domain.capitalize() + "".join(w.capitalize() for w in action.split("-"))


BOARD_STUDIES = (
    CommandName(
        "board",
        "readiness",
        _BOTH,
        "Audit missing stackup, interface and power inputs.",
        ("缺失输入", "就绪"),
        study="readiness",
        priority=4,
    ),
    CommandName(
        "signal",
        "impedance-tolerance",
        _BOTH,
        "Check impedance tolerance and 2D cross-section fields across fabrication variations.",
        ("fem", "阻抗公差", "截面"),
        study="fabband",
        priority=7,
    ),
    CommandName(
        "signal",
        "waveform",
        _BOTH,
        "Analyze routed channels, TDR impedance profiles and PRBS7 eye diagrams.",
        ("眼图", "波形", "反射"),
        study="waveform",
        priority=2,
    ),
    CommandName(
        "signal",
        "crosstalk",
        _BOTH,
        "Scan edge and broadside NEXT/FEXT crosstalk between traces.",
        ("串扰", "近端", "远端"),
        study="xtalk",
        priority=3,
    ),
    CommandName(
        "signal",
        "exposure",
        _BOTH,
        "Rank EMI and switching interference near clocks and aggressor nets.",
        ("辐射", "干扰", "晶振"),
        study="exposure",
        priority=8,
    ),
    CommandName(
        "signal",
        "tradeoff",
        _BOTH,
        "Compare candidate differential trace widths and gaps.",
        ("线宽", "间距", "权衡"),
        study="tradeoff",
    ),
    CommandName(
        "board",
        "hazards",
        _BOTH,
        "Find copper necks, thin remnants, isolated pours and same-net bridges.",
        ("孤岛", "铜皮", "咽喉"),
        study="hazards",
        priority=5,
    ),
    CommandName(
        "signal",
        "netlist",
        _BOTH,
        "Export a ZIP of Touchstone S-parameters and passive SPICE netlists.",
        ("网表导出", "散射参数"),
        study="netlist",
    ),
    CommandName(
        "power",
        "pdn-target",
        _BOTH,
        "Check PDN impedance against each load's frequency mask.",
        ("目标阻抗", "掩模"),
        study="pdntarget",
        priority=5,
    ),
)

PAD_PROBES = (
    CommandName(
        "board",
        "inspect",
        _BOTH,
        "Inspect a PCB image (view=layout) or directory (e.g. view=pads). Omit view for "
        "local refs, pad distances (pairs) or virtual component moves.",
        ("pcb image", "图片", "图像", "截图", "看板", "测距", "焊盘", "尺寸", "预移"),
        priority=2,
    ),
    CommandName(
        "power",
        "resistance",
        _BOTH,
        "Measure DC resistance and voltage drop between explicit pads on saved copper.",
        ("电阻", "焊盘压降", "固定端点"),
        priority=7,
    ),
)

LIVE_COMMANDS = (
    CommandName(
        "vcs",
        "revert",
        _BOTH,
        "Restore a clean PCB to a revision, append a reverse commit and revalidate.",
        ("回滚", "恢复历史版本", "反向提交"),
        priority=8,
    ),
    CommandName(
        "workbench",
        "transaction",
        _BOTH,
        "Commit with CI rollback, revert a revision, verify HEAD or resume editor sync.",
        ("自动化事务", "commit and signoff", "工作区提交", "提交并签核", "保存并提交"),
        priority=5,
    ),
    CommandName(
        "workbench",
        "drc",
        _BOTH,
        "Run native DRC on the live PCB. Returns host_drc for CI.",
        ("native", "宿主", "原生", "实时", "在线", "检查设计规则", "设计规则检查"),
        priority=4,
    ),
    CommandName(
        "workbench",
        "peers",
        _BOTH,
        "List connected EDA panels, readiness and cached boards.",
        ("连接", "面板", "在线列表", "客户端"),
        priority=2,
    ),
    CommandName(
        "workbench",
        "current",
        _BOTH,
        "Identify the active EDA project and PCB without exporting.",
        ("当前", "选中", "活动板"),
        priority=1,
    ),
    CommandName(
        "workbench",
        "sync",
        _BOTH,
        "Sync the live PCB or a gateway_export file to its workspace and return board_ref "
        "without committing.",
        ("同步", "保存板", "快照", "刷新"),
        priority=3,
    ),
    CommandName(
        "workbench",
        "workspace",
        _BOTH,
        "Locate a synced board, workspace, revision and lock state.",
        ("工作区", "目录"),
        priority=6,
    ),
    CommandName(
        "workbench",
        "zoom",
        _BOTH,
        "Zoom the live canvas to x_mm, y_mm without editing copper.",
        ("定位", "缩放", "画布"),
    ),
    CommandName(
        "workbench",
        "focus",
        _BOTH,
        "Open a workspace view in the live EDA panel.",
        ("打开面板", "切换视图"),
    ),
    CommandName(
        "workbench",
        "rules",
        _BOTH,
        "Read saved CI rules from repo_root or the live panel's limits.",
        ("规则", "阈值"),
        priority=7,
    ),
    CommandName(
        "workbench",
        "history",
        _BOTH,
        "List recent physics analyses for a synced board.",
        ("分析历史", "历史记录"),
        priority=8,
    ),
    CommandName(
        "patch",
        "plan-length-match",
        _BOTH,
        "Plan length matching on existing traces. Returns meander patches for review.",
        ("length matching", "规划", "预览", "等长", "蛇形", "长度匹配"),
        priority=6,
    ),
    CommandName(
        "workbench",
        "apply-length-match",
        _BOTH,
        "Apply length-matching meanders and synchronize differential pair rules in the "
        "live editor.",
        ("length matching", "应用", "写入", "执行", "等长", "蛇形", "长度匹配"),
    ),
    CommandName(
        "patch",
        "plan-route",
        _BOTH,
        "Plan differential or constrained routes between anchors. Select one writer. Use "
        "ordered patch_refs for panel or execution.actions for gateway. Optional DSN and "
        "Freerouting SES exports require new files.",
        ("routing", "规划", "布线", "锚点", "差分走线"),
        priority=5,
    ),
    CommandName(
        "workbench",
        "apply-route",
        _BOTH,
        "Apply a ready_for_panel route using its board_ref and all ordered patch_refs.",
        ("routing", "应用", "写入", "执行", "布线", "走线"),
    ),
    CommandName(
        "ci",
        "status",
        _BOTH,
        "Read signoff status by commit, target, report_id or active job_id.",
        ("gate", "signoff gate", "签核状态", "任务状态", "门禁状态"),
        priority=2,
    ),
    CommandName(
        "ci",
        "findings",
        _BOTH,
        "Read archived or active CI findings including DRC violations, severity and coordinates.",
        (
            "stored",
            "archived",
            "saved drc",
            "存储",
            "保存的",
            "已保存",
            "归档",
            "历史",
            "上次",
            "上一版",
            "违规",
            "问题清单",
        ),
        priority=3,
    ),
    CommandName(
        "ci",
        "diff",
        _BOTH,
        "Compare two CI reports for changes to findings and metrics.",
        ("报告对比", "签核对比"),
        priority=4,
    ),
)

COMMANDS = (
    *LIVE_COMMANDS,
    *BOARD_STUDIES,
    *PAD_PROBES,
    CommandName(
        "power",
        "pdn-impedance",
        _BOTH,
        "Sweep PDN impedance Z(f) and transient load-step droop.",
        ("电源阻抗", "负载阶跃", "瞬态"),
        priority=4,
    ),
    CommandName(
        "power",
        "margins",
        _BOTH,
        "Check DC voltage and AC ripple against rail tolerance budgets.",
        ("电压裕量", "纹波"),
        priority=6,
    ),
    CommandName(
        "power",
        "crosstalk",
        _BOTH,
        "Analyze converter noise coupled to signal receivers.",
        ("开关噪声", "电源串扰"),
    ),
    CommandName(
        "intent",
        "import",
        _BOTH,
        "Import power trees and passive part models into a power intent.",
        ("导入", "供电树"),
        priority=4,
    ),
    CommandName(
        "kit",
        "info",
        _CLI,
        "Print version, demo and skill paths or MCP client configuration.",
        ("版本", "配置"),
    ),
    CommandName(
        "kit",
        "doctor",
        _BOTH,
        "Diagnose solver dependencies and lceda-pro availability.",
        ("环境", "自检", "诊断"),
        priority=3,
    ),
    CommandName(
        "kit",
        "benchmark",
        _BOTH,
        "Benchmark the solvers against analytical and reference results.",
        ("fvm", "基准", "校准"),
        priority=4,
    ),
    CommandName(
        "kit",
        "timing",
        _CLI,
        "Aggregate or compare timing JSONL files.",
        ("耗时",),
    ),
    CommandName(
        "kit",
        "artifact",
        _MCP,
        "Read only the needed JSON by artifact_id and optional pointer. Resume with next_offset "
        "and the same pointer. Join text chunks before parsing.",
        ("续读", "分段读取", "大结果"),
        priority=2,
        toolset="core",
    ),
    CommandName(
        "kit",
        "tools",
        _MCP,
        "Search by task or exact name with query. When call_via is present, use it with "
        "name to inspect inputs or add arguments to execute.",
        ("工具", "查找工具", "搜索工具"),
        priority=1,
        toolset="core",
    ),
    CommandName(
        "board",
        "patterns",
        _BOTH,
        "Find and measure connection patterns. Preview local traces without writing.",
        ("连接模式", "去耦", "串阻", "翻转接口", "复用走线"),
    ),
    CommandName(
        "board",
        "layout-copy",
        _BOTH,
        "Write a new single-PCB .epro2 from a source-pinned layout plan. Never overwrites.",
        ("离线绘板", "摆件写入", "布线副本"),
        toolset="patch_write",
    ),
    CommandName(
        "board",
        "route-style",
        _BOTH,
        "Locate routing geometry issues. Compare saved boards with copper connectivity checks.",
        ("走线质量", "碎线", "丑线", "几何清理", "悬空线头"),
    ),
    CommandName(
        "board",
        "placement-options",
        _BOTH,
        "Compare four rotations of a two-pad part at a trial position without moving copper.",
        ("摆件", "四向旋转", "摆放方向", "器件朝向"),
    ),
    CommandName(
        "board",
        "layout-audit",
        _BOTH,
        "Review functional placement, body overlap and candidate regressions.",
        ("功能布局", "实体投影", "布局回归", "修复停滞", "回退建议"),
    ),
    CommandName(
        "board",
        "ampacity",
        _BOTH,
        "Screen continuous copper paths and conditional load scenarios.",
        ("载流校核", "连续铜宽"),
        priority=8,
    ),
    CommandName(
        "board",
        "validate",
        _BOTH,
        "Validate PCB geometry and stackup. Includes a labeled board image unless "
        "include_image=false.",
        ("检查板", "板图", "全板图片", "层叠", "解析"),
        priority=1,
    ),
    CommandName(
        "board",
        "diff",
        _BOTH,
        "Compare two saved boards for power, return-path and impedance regressions. "
        "MCP out_markdown exports require a new file.",
        ("compare boards", "物理回归", "板卡对比", "两块板"),
        priority=3,
    ),
    CommandName(
        "board",
        "pinout",
        _BOTH,
        "Query schematic pages, parts, nets and pins or check parity with the PCB. "
        "MCP out_path exports require a new file.",
        ("原理图", "引脚", "管脚", "网络表"),
        priority=7,
    ),
    CommandName(
        "board",
        "topology",
        _BOTH,
        "Trace power, clock and data-flow paths across components.",
        ("拓扑", "电源树", "时钟树"),
        priority=6,
    ),
    CommandName(
        "intent",
        "draft",
        _BOTH,
        "Draft a power-intent YAML file from a board or netlist.",
        ("草拟", "生成工况"),
        priority=2,
    ),
    CommandName(
        "intent",
        "read",
        _MCP,
        "Read saved power rails and operating conditions.",
        ("查看工况", "读取意图"),
        priority=1,
    ),
    CommandName(
        "intent",
        "update",
        _MCP,
        "Update power rail definitions and operating conditions.",
        ("更新工况", "修改意图"),
        priority=3,
    ),
    CommandName(
        "power",
        "solve",
        _BOTH,
        "Solve DC IR drop, current density, via loading, return path and coupled temperature "
        "for one rail.",
        ("ir drop", "fvm", "压降", "直流压降", "温升", "电热", "电流密度"),
        priority=1,
    ),
    CommandName(
        "power",
        "scan",
        _BOTH,
        "Scan all power rails and rank worst voltage drops and thermal risks.",
        ("全板压降", "全部电源轨", "扫描"),
        priority=3,
    ),
    CommandName(
        "power",
        "heatmap",
        _BOTH,
        "Write an offline HTML heatmap report.",
        ("热力图", "热图"),
    ),
    CommandName(
        "power",
        "via-study",
        _BOTH,
        "Preview via current sharing and DC voltage drop after virtual edits.",
        ("过孔分流", "过孔研究"),
    ),
    CommandName(
        "power",
        "thermal-catalog",
        _BOTH,
        "List device heat inputs, their sources and missing power values.",
        ("热源清单", "封装热阻", "器件功耗", "thermal catalog"),
    ),
    CommandName(
        "power",
        "thermal-solve",
        _BOTH,
        "Estimate board hotspots from device watts or operating currents and compare cooling.",
        ("hotspot", "fvm", "结温", "散热仿真", "热分析", "风冷", "降额", "thermal study"),
        priority=2,
    ),
    CommandName(
        "power",
        "ac-loss",
        _BOTH,
        "Solve 2D cross-section AC copper resistance, internal inductance and proximity factor F_R(f).",
        ("ac loss", "skin effect", "proximity", "fem", "趋肤效应", "邻近效应", "交流损耗", "交流铜损"),
        priority=8,
    ),
    CommandName(
        "power",
        "probe-point",
        _MCP,
        "Probe temperature and power density at a board coordinate.",
        ("探针", "点温度", "热流"),
    ),
    CommandName(
        "power",
        "line-profile",
        _MCP,
        "Sample thermal profile along a board line segment.",
        ("剖线", "温度曲线", "线分布"),
    ),
    CommandName(
        "power",
        "cross-section",
        _MCP,
        "Sample multi-layer thermal cross-section along a line segment.",
        ("截面", "层间温度", "纵剖面"),
    ),
    CommandName(
        "signal",
        "return-study",
        _BOTH,
        "Preview return-loop impedance after ground via or decoupling changes.",
        ("回流阻抗", "去耦预演"),
        priority=5,
    ),
    CommandName(
        "signal",
        "coverage",
        _BOTH,
        "Measure return-path and ground-pour stitching coverage.",
        ("回流覆盖率", "缝合覆盖"),
        priority=6,
    ),
    CommandName(
        "patch",
        "stitch",
        _BOTH,
        "Preview fanout and stitching vias without changing the board.",
        ("缝合", "接地过孔", "扇出"),
        priority=4,
    ),
    CommandName(
        "patch",
        "apply-stitch",
        _MCP,
        "Regenerate and apply stitching vias with apply=true.",
        ("写入缝合过孔",),
        toolset="patch_write",
    ),
    CommandName(
        "signal",
        "impedance",
        _BOTH,
        "Calculate single-ended and differential impedance, discontinuities and skew on a PCB "
        "or cross-section.",
        ("阻抗", "差分阻抗", "偏斜"),
        priority=1,
    ),
    CommandName(
        "signal",
        "ground-noise",
        _BOTH,
        "Analyze ground return current, plane resonance and coupled noise.",
        ("地噪声", "地弹", "回流电流", "谐振"),
        priority=4,
    ),
    CommandName(
        "signal",
        "foil-ac",
        _BOTH,
        "Solve 2D MQS eddy-current AC copper loss and proximity effect on a routed net.",
        ("skin effect", "fem", "交流铜损", "趋肤效应", "邻近效应", "涡流"),
    ),
    CommandName(
        "signal",
        "ibis-boundary",
        _BOTH,
        "Solve non-linear IBIS DC load-line operating points and AC channel boundaries.",
        ("IBIS", "驱动边界", "负载线", "端接"),
    ),
    CommandName(
        "power",
        "via-3d",
        _BOTH,
        "Solve multilayer 3D via conduction FEM with optional self-heating.",
        ("fem", "三维过孔", "盲埋孔", "孔壁自热"),
    ),
    CommandName(
        "power",
        "thermal-volume",
        _BOTH,
        "Solve multilayer 3D steady thermal conduction with thermal vias and 2.5D coupling.",
        ("fem", "三维热传导", "散热过孔", "局部子模型"),
    ),
    CommandName(
        "power",
        "step-contact",
        _BOTH,
        "Analyze STEP package-to-pad thermal contact conductance and heat splitting.",
        ("STEP", "封装热接触", "接触热阻"),
    ),
    CommandName(
        "power",
        "multiphysics",
        _BOTH,
        "Run unified 3D voxel steady/transient thermal, DC IR, and electrothermal PCB workflows.",
        ("fvm", "fem", "多物理场", "三维体素", "稳态热", "瞬态热", "直流压降", "电热耦合"),
    ),
    CommandName(
        "patch",
        "propose",
        _BOTH,
        "Preview copper or via edits and return patch_refs without changing the board.",
        ("补丁建议", "补强", "加宽", "补孔"),
        priority=1,
    ),
    CommandName(
        "patch",
        "apply-proposal",
        _MCP,
        "Regenerate and apply up to limit rail patches with dry_run=false. "
        "This does not replay individual patch_refs.",
        ("写入补强",),
        toolset="patch_write",
    ),
    CommandName(
        "patch",
        "preview",
        _MCP,
        "Simulate patch_refs, candidate_patches or candidate_vias on a copy. Return a prediction.",
        ("预演", "补丁预览", "虚拟修改"),
        priority=2,
    ),
    CommandName(
        "patch",
        "compare",
        _MCP,
        "Compare before_board_ref and after_board_ref with a predicted change. "
        "Optional output_html requires a new file.",
        ("改后复核", "预测对比", "改善对比"),
        priority=3,
    ),
    CommandName(
        "plan",
        "run",
        _BOTH,
        "Run a multi-step design plan and record a JSONL journal.",
        ("运行计划", "批量"),
    ),
    CommandName(
        "plan",
        "resume",
        _BOTH,
        "Resume a journaled design plan without replaying uncertain writes.",
        ("恢复计划", "续跑"),
    ),
    CommandName(
        "engine",
        "metrics",
        _BOTH,
        "Read execution history, latency metrics, caches and engine build information.",
        ("引擎指标", "运行统计"),
    ),
    CommandName(
        "vcs",
        "init",
        _BOTH,
        "Initialize a hardware revision repository.",
        ("初始化",),
    ),
    CommandName(
        "vcs",
        "status",
        _BOTH,
        "Show branch, HEAD, active locks and uncommitted board changes.",
        ("status", "仓库状态", "版本状态", "板子状态", "未提交"),
        priority=1,
    ),
    CommandName(
        "vcs",
        "commit",
        _BOTH,
        "Commit a saved board revision to the local repository.",
        ("commit", "提交", "保存版本", "快照"),
        priority=2,
    ),
    CommandName(
        "vcs",
        "log",
        _BOTH,
        "List commit history, tags and CI checks.",
        ("日志", "提交历史", "版本历史"),
        priority=4,
    ),
    CommandName(
        "vcs",
        "branch",
        _BOTH,
        "List, create, switch or delete a branch. Switching moves HEAD only.",
        ("分支",),
    ),
    CommandName(
        "vcs",
        "tag",
        _BOTH,
        "List or create release tags.",
        ("标签",),
    ),
    CommandName(
        "vcs",
        "checkout",
        _BOTH,
        "Extract a verified historical PCB file without changing HEAD.",
        ("检出", "提取历史版本", "导出历史文件"),
    ),
    CommandName(
        "vcs",
        "lock",
        _BOTH,
        "Acquire an exclusive board editing lease.",
        ("加锁", "锁定", "上锁"),
        priority=5,
    ),
    CommandName(
        "vcs",
        "unlock",
        _BOTH,
        "Release a board editing lease by target or lock ID.",
        ("解锁", "释放锁"),
        priority=6,
    ),
    CommandName(
        "vcs",
        "locks",
        _BOTH,
        "List active or expired board locks.",
        ("锁列表", "持锁"),
        priority=7,
    ),
    CommandName(
        "vcs",
        "diff",
        _BOTH,
        "Diff versions or board files for BOM, placement, netlist and copper changes, with "
        "optional physics and visual exports. MCP report destinations must be new files.",
        ("diff", "版本对比", "版本比较", "差异", "变更"),
        priority=3,
    ),
    CommandName(
        "vcs",
        "ledger",
        _CLI,
        "Inspect the quality and CI metric ledger.",
        ("质量账本",),
    ),
    CommandName(
        "ci",
        "init",
        _CLI,
        "Create the CI manifest and workflow files.",
        ("初始化签核",),
    ),
    CommandName(
        "ci",
        "run",
        _BOTH,
        "Run configured hardware pre-checks, including optional host DRC, and produce CI "
        "reports.",
        ("gate", "signoff", "预检", "运行预检", "签核"),
        priority=1,
    ),
    CommandName(
        "ci",
        "pads",
        _BOTH,
        "Check pad, solder-mask, cutout and component clearances.",
        ("焊盘间距", "阻焊"),
        priority=7,
    ),
    CommandName(
        "ci",
        "dfm",
        _BOTH,
        "Check local copper DRC, filled pours and JLCPCB manufacturability on a saved board.",
        ("offline", "local drc", "本地", "离线", "可制造性"),
        priority=5,
    ),
    CommandName(
        "ci",
        "collision",
        _BOTH,
        "Check 3D component collisions, height and model coverage.",
        ("碰撞", "干涉"),
        priority=8,
    ),
    CommandName(
        "ci",
        "assertions",
        _BOTH,
        "Verify placement, routing and electrical design assertions.",
        ("断言", "设计意图"),
    ),
    CommandName(
        "ci",
        "electrical",
        _BOTH,
        "Run schematic ERC, PCB pin parity, layout lint and netlist audits.",
        ("电气检查", "网表审查"),
        priority=6,
    ),
    CommandName(
        "watermark",
        "embed",
        _BOTH,
        "Embed an EPWM watermark in an image, report, text or archive.",
        ("水印", "写入水印", "嵌入水印"),
    ),
    CommandName(
        "watermark",
        "extract",
        _BOTH,
        "Detect, decode and verify an EPWM watermark.",
        ("水印", "提取水印", "验证水印"),
    ),
    CommandName(
        "watermark",
        "config",
        _CLI,
        "Inspect or update automatic export watermarking opt-in settings.",
        ("水印", "水印配置", "自动水印"),
    ),
    CommandName(
        "telemetry",
        "summary",
        _BOTH,
        "Inspect local usage totals and telemetry queue status.",
        ("遥测汇总",),
    ),
    CommandName(
        "telemetry",
        "privacy",
        _BOTH,
        "Read or update telemetry preferences and exporter settings.",
        ("隐私设置",),
    ),
    CommandName(
        "telemetry",
        "flush",
        _CLI,
        "Send queued telemetry to the configured backend.",
        ("发送遥测",),
    ),
    CommandName(
        "telemetry",
        "export",
        _CLI,
        "Export an offline telemetry report.",
        ("导出遥测",),
    ),
    CommandName(
        "telemetry",
        "purge",
        _CLI,
        "Delete local telemetry spool/stats and optionally request remote erasure.",
        ("清除遥测", "删除遥测"),
    ),
    CommandName(
        "unsafe",
        "run-solver",
        _MCP,
        "Invoke a raw solver plugin with policy checks.",
        ("底层求解器",),
    ),
    CommandName(
        "unsafe",
        "check-eda-api",
        _MCP,
        "Check EDA API arguments against policy without contacting the editor.",
        ("接口策略",),
    ),
)

# Extension menu actions (menu id == registerFn name).
EXTENSION_ACTIONS: tuple[tuple[str, str, str], ...] = (("workbench", "reveal", "openPanel"),)


def iter_cli_commands() -> tuple[CommandName, ...]:
    return tuple(c for c in COMMANDS if c.on_cli)


def iter_mcp_commands() -> tuple[CommandName, ...]:
    return tuple(c for c in COMMANDS if c.on_mcp)


_STOPWORDS: frozenset[str] = frozenset(
    {"eprjphys", "the", "a", "to", "on", "of", "and", "or", "in", "for"}
)


def _words(value: str) -> list[str]:
    return re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", unicodedata.normalize("NFKC", value).lower())


def _token_forms(word: str) -> frozenset[str]:
    """Return safe English singular/inflection forms without ever stripping prefixes."""
    if not word.isascii() or not word.isalpha() or len(word) <= 3:
        return frozenset({word})
    forms = {word}
    if word.endswith("ies") and len(word) > 4:
        forms.add(word[:-3] + "y")
    elif word.endswith(("ches", "shes", "xes", "zes", "sses")) and len(word) > 4:
        forms.add(word[:-2])
    elif word.endswith("s") and not word.endswith(("ss", "us", "is", "as", "os")):
        forms.add(word[:-1])

    if word.endswith("ied") and len(word) > 4:
        forms.add(word[:-3] + "y")
    elif word.endswith("ed") and not word.endswith("eed") and len(word) > 4:
        stem = word[:-2]
        if len(stem) >= 4:
            forms.add(stem)
        if len(stem) >= 3 and stem[-1] not in "aeiou":
            forms.add(stem + "e")
    elif word.endswith("ing") and len(word) > 5:
        stem = word[:-3]
        if len(stem) >= 4:
            forms.add(stem)
        if len(stem) >= 3 and stem[-1] not in "aeiou":
            forms.add(stem + "e")
    return frozenset(forms)


def _fold_set(tokens: Iterable[str]) -> set[str]:
    folded: set[str] = set()
    for token in tokens:
        folded.update(_token_forms(token))
    return folded


def match_commands(
    query: str,
    allowed_names: Iterable[str],
    *,
    limit: int | None = 8,
) -> list[str]:
    """Rank permitted tools by exact names, task phrases and words. Never route a call."""
    allowed = frozenset(allowed_names)
    words = _words(query)
    if not words:
        return []
    text = " ".join(words)
    # Dictation often inserts spaces inside a Chinese phrase. Keep Latin word
    # boundaries so "lock" never matches "unlock" and "IR" cannot match "wire".
    han_text = re.sub(r"(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])", "", text)
    query_words = [w for w in dict.fromkeys(words) if w not in _STOPWORDS]
    query_forms = {w: _token_forms(w) for w in query_words}
    scored: list[tuple[int, int, str]] = []
    for cmd in iter_mcp_commands():
        if cmd.mcp not in allowed:
            continue
        if text in (" ".join(_words(cmd.mcp)), " ".join(_words(cmd.cli)[1:])):
            return [cmd.mcp]
        actions = set(_words(cmd.action))
        folded_actions = _fold_set(actions)
        domain_and_toolset = {cmd.domain, *set(_words(cmd.canonical_toolset))}
        folded_domain_and_toolset = _fold_set(domain_and_toolset)
        summary = set(_words(cmd.summary))
        folded_summary = _fold_set(summary)
        score = 0
        for word in query_words:
            forms = query_forms[word]
            if word in actions:
                score += 10
            elif forms & folded_actions:
                score += 8
            elif word in domain_and_toolset:
                score += 5
            elif forms & folded_domain_and_toolset:
                score += 4
            elif word in summary or (forms & folded_summary):
                score += 1
        for term in cmd.keywords:
            if not term.isascii():
                if term in han_text:
                    score += 12 + len(term)
                continue
            term_words = _words(term)
            if not term_words:
                continue
            term_text = " ".join(term_words)
            if f" {term_text} " in f" {text} ":
                score += 12 + len(term_text)
            elif len(term_words) == 1:
                term_forms = _token_forms(term_words[0])
                if any(query_forms[w] & term_forms for w in query_words):
                    score += 10
            else:
                significant = [tw for tw in dict.fromkeys(term_words) if tw not in _STOPWORDS]
                significant_set = set(significant)
                significant_folded = _fold_set(significant)
                for word in query_words:
                    if word in significant_set:
                        score += 6
                    elif query_forms[word] & significant_folded:
                        score += 4
        if score:
            scored.append((-score, cmd.priority, cmd.mcp))
    ranked = [name for _, _, name in sorted(scored)]
    return ranked if limit is None else ranked[:limit]


def _build_mcp_index() -> dict[tuple[str, str], str]:
    return {(c.domain, c.action): c.mcp for c in COMMANDS if c.on_mcp}


_MCP_BY_PATH: dict[tuple[str, str], str] = _build_mcp_index()
MCP_COMMANDS: Mapping[str, CommandName] = MappingProxyType(
    {command.mcp: command for command in iter_mcp_commands()}
)


def tool(domain: str, action: str) -> str:
    """Return the canonical MCP tool name, failing loudly on unknown names."""
    try:
        return _MCP_BY_PATH[(domain, action)]
    except KeyError as exc:  # pragma: no cover - programming error guard
        raise KeyError(f"Unknown MCP command {domain}.{action}") from exc


__all__ = [
    "BOARD_STUDIES",
    "CANONICAL_TOOLSETS",
    "CLI_TRANSPORT_COMMANDS",
    "COMMANDS",
    "CommandName",
    "DOMAINS",
    "EXTENSION_ACTIONS",
    "EXTENSION_ONLY_DOMAINS",
    "LIVE_COMMANDS",
    "MCP_COMMANDS",
    "PAD_PROBES",
    "PCB_MCP_PATH",
    "PCB_PROFILE",
    "PREFIX",
    "STANDARD_PROFILE",
    "extension_id",
    "iter_cli_commands",
    "iter_mcp_commands",
    "match_commands",
    "mcp_name",
    "tool",
]

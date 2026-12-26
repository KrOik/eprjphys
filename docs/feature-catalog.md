# EprjPhys 功能名录（Feature Catalog）

> 这里按工作场景索引 CLI、MCP、HTTP Bridge、扩展界面与专题文档。完整命令清单、参数和服务约定统一见[工具和服务接口约定](../skills/eprjphys/tool-contract.md)。

---

## 一、按业务域的全景功能矩阵

> 说明：表内 `—` 表示该端暂未直接暴露对应入口；CLI 统一前缀为 `eprjphys <域> <动作>`，MCP 统一前缀为 `eprjphys_<域>_<动作>`。

### 1. 板卡接入、结构审计与拓扑提取（`board`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 板卡解析与结构校验 | 解析 `.eprj3`/`.epro2`/`.epcb2` 几何与叠层，并执行 V4 `.eprj3`/`.epro2` 容器格式完整性校验（`DOCHEAD`、`(ticket, id)` 唯一性、`NO_CONNECT` 实例路径与跨文档引用） | `board validate` | `eprjphys_board_validate` | `POST /api/v1/inspect`<br>`GET /api/v1/board/scene` | 顶栏连接工程 / 同步 PCB | [`README.md`](../README.md) |
| 仿真准备度审计 | 审计缺失叠层、高速接口、电源树与建模输入 | `board readiness` | `eprjphys_board_readiness` | `POST /api/v1/board/readiness` | 物理工作区 → 完整性/准备度入口 | [`docs/si-models.md`](si-models.md) |
| PCB 局部几何测量 | 选板，分窗查板框、覆盖率、器件、焊盘、线、孔、铺铜与禁布。试算相对移动或绝对位姿，核对保存版本的锚点、角度、焊盘、间距与铜路径 | `board inspect` | `eprjphys_board_inspect` | — | — | [测量指南](../skills/eprjphys/workflows/pad-measurements.md) |
| 原理图/工程引脚与网表提取 | CLI 与 MCP 按图页、器件、网络、引脚检索与分页，支持全量导出 | `board pinout` | `eprjphys_board_pinout` | `POST /api/v1/pinout/extract` | 物理工作区 → 引脚表导出 | [`README.md`](../README.md) |
| 板级拓扑与器件目录 | 提取电源树、时钟树、数据流级联、定向通路寻路与器件类目 | `board topology` | `eprjphys_board_topology` | `POST /api/v1/topology/extract` | 独立工作台「拓扑」（`Alt+7`） | [`README.md`](../README.md#板级拓扑与器件识别) |
| 跨版本物理回归对比 | 核对几何与 BOM 版本，比较多轨 IR-Drop、热峰、跨分割与阻抗回归并生成 Markdown 报告 | `board diff` | `eprjphys_board_diff` | `POST /api/v1/report/comparison` | 设计审查工作区（`Alt+2`） | [`README.md`](../README.md) |

### 2. 电源意图与器件模型配置（`intent`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 电源意图草稿生成 | 从板卡或网表自动推断并生成未确认的 `power-intent.yaml` | `intent draft` | `eprjphys_intent_draft` | `GET/POST /api/v1/intent` | 物理工作区 → 电源工况/意图配置 | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |
| 电源意图只读查看 | 读取当前电源轨配置、源/载与器件功耗参数 | — | `eprjphys_intent_read` | `GET /api/v1/intent` | 物理工作区 → 电源工况/意图配置 | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |
| 电源意图编辑更新 | 修改并确认电源轨电压、电流、权重与器件功耗 | — | `eprjphys_intent_update` | `POST /api/v1/intent` | 物理工作区 → 电源工况/意图配置 | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |
| 电源树与无源模型导入 | 导入电源树拓扑与 MLCC/无源器件寄生模型库 | `intent import` | `eprjphys_intent_import` | `POST /api/v1/integrity` (`action=hydrate`) | 物理工作区 → 电源完整性面板「导入」 | — |

### 3. 电源完整性、电热耦合与 PDN 分析（`power`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 2.5D 直流压降、过孔与电热求解 | FVM 直流 IR-Drop、过孔载流、IPC-2152 双向电热耦合、回流跨分割与 ROI 局部加密，MCP 关联热点和可编辑走线编号 | `power solve` | `eprjphys_power_solve` | `POST /api/v1/analyze` | 物理工作区（`Alt+1`）→ 问题总览 / 压降与载流 / 过孔载流 / 地平面跨分割 | — |
| 固定焊盘直流测量 | 同网独立端点对或多负载求解，比较保存版本与网格敏感性 | `power resistance` | `eprjphys_power_resistance` | — | — | [测量指南](../skills/eprjphys/workflows/pad-measurements.md) |
| 全板多电源轨批量初筛 | 扫描全板电源轨并按压降、温升与过孔利用率最差优先排序 | `power scan` | `eprjphys_power_scan` | `POST /api/v1/scan-rails` | 物理工作区 → 「全板电源」页签 | — |
| 离线单文件 HTML 热力图报告 | 生成零外链可交互单文件 HTML 压降/电流密度/温度报告 | `power heatmap` | `eprjphys_power_heatmap` | `POST /api/v1/analyze`（随结果导出） | 物理工作区 → 导出离线报告 | [`README.md`](../README.md) |
| 过孔分流增量试算 | 比较过孔、走线和补强的压降、损耗与分流，支持带工况文件的 K/W/M 联合试算 | `power via-study` | `eprjphys_power_via_study` | `POST /api/v1/study/dc-via/preview` | 物理工作区 → 勾选过孔建议 →「预览过孔分流」 | — |
| 按 IC 负载 PDN 目标阻抗检查 | 对比各 IC 负载端去耦阻抗与目标阻抗掩模 | `power pdn-target` | `eprjphys_power_pdn_target` | `POST /api/v1/power/pdntarget` | 物理工作区 → 完整性面板 | [`docs/si-models.md`](si-models.md) |
| PDN 频域阻抗扫频与负载阶跃 | 扫描差分 PDN 阻抗曲线与瞬态负载阶跃响应 | `power pdn-impedance` | `eprjphys_power_pdn_impedance` | `POST /api/v1/integrity` | 物理工作区 → 电源完整性面板 | — |
| 电源双边电压容差预算 | 检查静态/纹波/阶跃叠加下的双边电压裕量 | `power margins` | `eprjphys_power_margins` | `POST /api/v1/integrity` | 物理工作区 → 电源完整性面板 | — |
| 开关电源噪声对信号接收端串扰 | 分析开关电源纹波与磁/容耦合在敏感接收端的噪声 | `power crosstalk` | `eprjphys_power_crosstalk` | `POST /api/v1/integrity` | 物理工作区 → 电源完整性面板 | — |

### 4. 信号完整性、地回流与覆铜覆盖审计（`signal`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 准静态单端/差分阻抗与偏斜预检 | 微带/带状线 Z0、阻抗突变、差分 Zdiff、耦合度与延时偏斜扫描 | `signal impedance` | `eprjphys_signal_impedance` | `POST /api/v1/impedance` | 物理工作区 → 「阻抗与差分」页签 | [`docs/si-models.md`](si-models.md) |
| 制板公差带与二维截面场分析 | 对比制板蚀刻/介电公差带与 2D 截面电磁场阻抗 | `signal impedance-tolerance` | `eprjphys_signal_impedance_tolerance` | `POST /api/v1/signal/fabband` | 物理工作区 → 完整性面板 | [`docs/si-models.md`](si-models.md) |
| 高速通道、TDR 与 PRBS7 眼图 | 宽带互连通道损耗、TDR 阶跃与 PRBS7 眼图评估 | `signal waveform` | `eprjphys_signal_waveform` | `POST /api/v1/signal/waveform` | 物理工作区 → 完整性面板 | [`docs/si-models.md`](si-models.md) |
| 边缘/宽边近远端串扰扫描 | 扫描同层边缘与跨层宽边 NEXT/FEXT 耦合 | `signal crosstalk` | `eprjphys_signal_crosstalk` | `POST /api/v1/signal/xtalk` | 物理工作区 → 完整性面板 | [`docs/si-models.md`](si-models.md) |
| Touchstone 与无源 SPICE 网表导出 | 打包导出标准 Touchstone（`.sNp`）与无源 SPICE 网表 ZIP | `signal netlist` | `eprjphys_signal_netlist` | `POST /api/v1/signal/netlist` | 物理工作区 → 完整性面板 | [`docs/si-models.md`](si-models.md) |
| 2.5D 铜层 GND 地回流与噪声扫描 | 地回流电流分布、平面谐振、噪声注入、上升时间扫描与耦合矩阵 | `signal ground-noise` | `eprjphys_signal_ground_noise` | `POST /api/v1/gnd-return/identify`<br>`POST /api/v1/gnd-return/scan` | 独立工作台「地回流」（`Alt+6`） | — |
| 地孔与去耦电容换值回路试算 | 比较地孔或换值的回路与转移阻抗，联合试算可对比同封装换料、安装证据和单项排名 | `signal return-study` | `eprjphys_signal_return_study` | `POST /api/v1/study/return/preview` | 地回流工作台 → 「地孔与去耦」→ 换值/「加孔试算」 | — |
| 测地线换层回流与铺铜缝合覆盖审计 | 审计非地网过孔/PTH 焊盘到参考地过孔的测地距离，输出覆盖热图与未服务清单 | `signal coverage` | `eprjphys_signal_coverage` | `POST /api/v1/stitch/coverage`、`POST /api/v1/stitch/map` | 物理工作区 / 地回流工作台 → 「四步缝合与扇出」 | [`README.md`](../README.md#换层回流与四步缝合) |

### 5. 物理修复、虚拟 What-If 与四步缝合（`patch`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 自由空间补丁规划与 DRC 门控应用 | 只读提案返回对象、原始几何与补丁句柄，工程师手动 `--apply` 走 Expand-Contract 事务与 DRC 指纹回滚 | `patch propose` | `eprjphys_patch_propose` | `POST /api/v1/analyze`（生成建议）+ 宿主写入 | 物理工作区 → 「缝合地过孔」页签 & 走线加宽 | [`README.md`](../README.md) |
| 内存无损虚拟 What-If 预演 | 按句柄或受控候选预演加宽、推挤、铜颈补强、补孔与同封装电容，报告实际参与计算的子集及证据 | — | `eprjphys_patch_preview` | `POST /api/v1/what-if` | 物理工作区 → 走线加宽/补孔试算 | [`README.md`](../README.md) |
| 修复前后复检与对比报告 | 按改前与改后文件复算，核对快照变化、预测与重算偏差并输出离线对比报告 | — | `eprjphys_patch_compare` | `POST /api/v1/recheck` | 物理工作区 → 应用后一键复检 | [`README.md`](../README.md) |
| 四步扇出与 DRC 门控缝合 | 按焊盘扇出 → 电源缝合 → 换层回流 → 地缝合顺序规划并在嘉立创 EDA 中事务化应用 | `patch stitch` | `eprjphys_patch_stitch` | `POST /api/v1/stitch/plan`、`POST /api/v1/stitch/evaluate` | 物理工作区 / 地回流工作台 → 「四步缝合与扇出」 | [`README.md`](../README.md#换层回流与四步缝合) |

### 6. 硬件版本控制与二进制锁（`vcs`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 初始化硬件版本库 | 在工程目录初始化 `.eprjphys/` 内容寻址对象库（支持会话密钥加密） | `vcs init` | — | `POST /api/v1/vcs/init` | 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md#硬件版本控制hardware-vcs2d-可视化-diff-与-cicd-签核) |
| 查看仓库与锁状态 | 查看当前分支、HEAD、工作区脏状态与锁持有信息 | `vcs status` | `eprjphys_vcs_status` | `POST /api/v1/vcs/status` | 顶栏上下文条 + 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md) |
| 提交硬件快照 | 计算源板 SHA-256 并记录不可变规范化快照（可要求持锁提交） | `vcs commit` | `eprjphys_vcs_commit` | `POST /api/v1/vcs/commit` | 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md) |
| 查看提交时间线 | 列出历史修订快照、作者与校验摘要 | `vcs log` | `eprjphys_vcs_log` | `POST /api/v1/vcs/log` | 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md) |
| 分支管理 | 列出、创建或切换硬件设计分支 | `vcs branch` | — | `POST /api/v1/vcs/branches` | 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md) |
| 受保护发布标签 | 列出或创建不可变发布 Tag（可强制要求 CI 签核通过） | `vcs tag` | — | `POST /api/v1/vcs/tags` | 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md) |
| 逐字节检出恢复 | 按版本引用逐字节还原历史板文件 | `vcs checkout` | — | `POST /api/v1/vcs/checkout` | 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md) |
| 申请排他文件锁 | 申请带 TTL 与 Base SHA-256 漂移检测的二进制文件锁租约 | `vcs lock` | `eprjphys_vcs_lock` | `POST /api/v1/vcs/locks` | 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md) |
| 释放文件锁 | 释放已持有的排他文件锁租约 | `vcs unlock` | `eprjphys_vcs_unlock` | `POST /api/v1/vcs/locks` | 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md) |
| 查看锁持有列表 | 列出当前活跃或已过期的板文件锁 | `vcs locks` | `eprjphys_vcs_locks` | `POST /api/v1/vcs/locks` | 版本与锁工作区（`Alt+4`） | [`README.md`](../README.md) |
| 语义/几何 PCB Diff 与物理归因 | 比对 BOM、位姿、网表、叠层、铜皮与物理回归，支持 100% 离线 2D Canvas 可视化 Diff | `vcs diff` | `eprjphys_vcs_diff` | `POST /api/v1/vcs/diff`<br>`POST /api/v1/vcs/visual-diff` | 设计审查工作区（`Alt+2`） | [`README.md`](../README.md) |
| QoR 与 CI 指标台账 | 查询追加式 `ledger.jsonl` 质量趋势台账 | `vcs ledger` | — | `POST /api/v1/vcs/ledger` | 质量趋势工作区（`Alt+5`） | [`README.md`](../README.md) |

### 7. 硬件 CI/CD 签核（`ci`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 签核配置与 CI 模板脚手架 | 生成 `eprjphys.yaml` 及 GitHub / Gitea / Woodpecker CI 流水线模板 | `ci init` | — | `POST /api/v1/ci/templates` | 签核工作区（`Alt+3`） | [`docs/ci-templates/`](ci-templates/) |
| 多阶段只读硬件签核（S0–S5） | 执行多阶段约束检查与物理签核，输出 Markdown / JSON / SARIF / JUnit 报告 | `ci run` | `eprjphys_ci_run` | `POST /api/v1/ci/run`<br>`GET /api/v1/ci/progress` | 签核工作区（`Alt+3`） | [`README.md`](../README.md) |
| 真多边形焊盘/阻焊/挖槽/体下露铜核验 | 检验同网异件焊盘重叠、异网短路、绿油桥、板内挖槽与 Layer 48 体下露铜 | `ci pads` | `eprjphys_ci_pads` | `POST /api/v1/gate/padcheck` | 签核工作区（`Alt+3`）阻断项定位 | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |
| 局部铜皮 DRC 与 DFM 预检（`D001–D014`） | 检验真覆铜连通覆盖、最小线宽/孔环/钻孔、丝印压焊盘与 `<45°` 锐角折弯并评分 | `ci dfm` | `eprjphys_ci_dfm` | `POST /api/v1/gate/dfm` | 签核工作区（`Alt+3`） | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |
| 本地 3D 器件实体碰撞与浮高核验 | 纯本地 OBJ 网格连通体分割、BVH 三角求交、体素共享体积、浮高/下沉与 3D 覆盖率审计 | `ci collision` | `eprjphys_ci_collision` | `POST /api/v1/gate/collision` | 签核工作区（`Alt+3`）→ 「3D 实体干涉核验」 | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |
| 声明式布局/布线与电气意图核验 | 兼容 `design.json`（`pcb.review` / `expect`）与 `eprjphys.yaml`，核验 `R001–R104` 与 `I001–I008` | `ci assertions` | `eprjphys_ci_assertions` | `POST /api/v1/gate/assertions` | 签核工作区（`Alt+3`）阻断项定位 | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |
| 跨域电气 ERC、网表对账与原理图版面检查 | 运行 `E001–E008`/`W001–W003`、`sch↔pcb` 逐脚对账、`L001–L010` 与 `eprj3-netlist-audit/1` 审计包 | `ci electrical` | `eprjphys_ci_electrical` | `POST /api/v1/gate/electrical` | 签核工作区（`Alt+3`） | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |

### 8. 声明式多步工作流编排（`plan`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 执行声明式 DAG 计划 | 编译并拓扑分波执行 JSON/YAML 多步分析与检查计划，写入预写 JSONL 日志 | `plan run` | `eprjphys_plan_run` | 经 `POST /mcp` 调用 | — | [`README.md`](../README.md) |
| 从日志安全续跑 DAG 计划 | 读取 JSONL 预写日志续跑未完成节点（不自动重放不确定写操作） | `plan resume` | `eprjphys_plan_resume` | 经 `POST /mcp` 调用 | — | [`README.md`](../README.md) |

### 9. 本地守护进程、MCP 通道与多页协同

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 前台运行桥接与 MCP 服务 | 在前台启动本地 HTTP Bridge 与共享引擎进程 | `daemon run` | — | 全量 HTTP 服务 | 状态栏 / 引擎管理弹窗 | [`README.md`](../README.md#共享守护进程与-llm-优化-mcp-协议) |
| 后台拉起单实例守护进程 | 以后台分离模式启动单实例本地引擎（回环端口仲裁） | `daemon start` | — | `GET /health` | 扩展自动拉起 / 引擎管理弹窗 | [`README.md`](../README.md) |
| 探测本地引擎健康状态 | 检查运行状态、端口、版本与活跃租约 | `daemon status` | — | `GET /status`<br>`GET /api/v1/diagnostics` | 菜单「检测本地引擎服务」/ 状态栏 | [`README.md`](../README.md) |
| 安全停止本地守护进程 | 通过 CSRF 保护接口优雅停止守护进程 | `daemon stop` | — | `POST /control/stop` | 引擎管理弹窗 | [`README.md`](../README.md) |
| 进程内 MCP stdio 服务 | 直连本地内核，支持 `--profile pcb-probes` 三工具只读测量模式 | `mcp standalone` | — | — | — | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |
| 非阻塞 MCP stdio 代理 | 复用共享守护进程，支持 `--profile pcb-probes` 三工具只读测量模式 | `mcp stdio` | — | `POST /mcp` 或 `POST /mcp/pcb-probes` | — | [`README.md`](../README.md) |
| 暂停接收新任务 | 等待在途任务完成后可停止服务 | `daemon drain` | — | `POST /control/drain` | — | [本地 HTTP 服务接口](guide/automation/http-bridge-api.md) |
| 前台 HTTP 服务 | 共享回环服务和 MCP 会话 | `mcp serve-http` | — | `/mcp/static`、`/mcp`、`/mcp/dynamic`、`/mcp/pcb-probes` | — | [本地 HTTP 服务接口](guide/automation/http-bridge-api.md) |
| 执行历史与缓存统计 | 查询零 PII 执行环形缓冲、耗时与存储统计 | `engine metrics` | `eprjphys_engine_metrics` | `GET /api/v1/metrics/catalog`<br>`GET /api/v1/diagnostics` | 引擎管理弹窗 | [`README.md`](../README.md) |

> **守护进程底层基础设施路由**（供扩展与多页协作内部使用）：
> - 多页租约与任务分发：`GET /api/v1/sessions`、`POST /api/v1/sessions/{register,heartbeat,context,disconnect,dispatch,complete}`
> - 生命周期与可取消作业：`POST /api/v1/lifecycle/{register,heartbeat,release}`、`POST /api/v1/jobs/{list,cancel}`、`POST /api/v1/cache/clear`
> - 回环 OTA 热更新：`GET /ota/manifest`、`GET /ota/bundles/<sha256>.js`

### 10. 工具发现、制品读取与受控原始通道

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 动态工具发现 | 按任务检索，按会话启用或停用工具集 | — | `eprjphys_kit_tools` | `/mcp/dynamic` | — | [MCP 服务接入配置](guide/automation/mcp-integration.md) |
| 读取大结果 | 对返回的 `resource_uri` 读取全文或追加 `/slice/{json_pointer}` 访问局部 | — | `resources/read` | 经 MCP 会话调用 | — | [检索指南](../skills/eprjphys/workflows/pcb-queries.md) |
| 原始求解器插件调用（默认隐藏） | 显式启用 `--enable-unsafe` 后受策略约束调用底层求解器插件 | — | `eprjphys_unsafe_run_solver` | 经 `POST /mcp` 调用 | — | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |
| 原始 EDA API 调用（默认隐藏） | 显式启用 `--enable-unsafe` 后受 `ApiInvokePolicy` 护栏约束调用宿主 API | — | `eprjphys_unsafe_check_eda_api` | 经 `POST /mcp` 调用 | — | [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md) |

### 11. 全模态隐式盲水印（`watermark`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 织入 `EPWM v1` 隐式盲水印 | 向图像、离线 HTML、文本、JSON/SARIF/JUnit/CSV 或归档织入签名盲水印 | `watermark embed` | `eprjphys_watermark_embed` | 各导出产物自动织入 | 设置抽屉 → 隐式水印（默认关闭，开启后生效于 Canvas / 报告 / 剪贴板） | — |
| 盲提取与验签 | 盲检、解码并验证 `EPWM v1` 水印完整性（`mac_valid`） | `watermark extract` | `eprjphys_watermark_extract` | — | — | — |

### 12. 零 PII 遥测与隐私治理（`telemetry`）

> 零 PII 遥测随常规版本默认静默运行，由环境变量、命令行及本地配置统一管理，关闭指引见 [匿名遥测设置](guide/rules/telemetry-settings.md)。

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 本地遥测汇总查看 | 查看本地零 PII 汇总统计与上报队列状态 | `telemetry summary` | `eprjphys_telemetry_summary` | `GET /api/v1/telemetry/summary` | — | — |
| 遥测隐私开关与远端配置 | 查看或更新采集授权、退出开关与远端导出器配置 | `telemetry privacy` | `eprjphys_telemetry_privacy` | `GET/POST /api/v1/telemetry/config`<br>`POST /api/v1/telemetry/ingest` | — | — |
| 刷出队列事件 | 将本地排队事件推送至已配置的远端收集端 | `telemetry flush` | — | — | — | — |
| 导出离线遥测分析档案 | 导出零 PII 离线遥测分析汇总文件 | `telemetry export` | — | — | — | — |

### 13. 工具自检、基准标定与耗时观测（`kit`）

| 功能 | 说明 | CLI | MCP | HTTP Bridge | 扩展 UI 入口 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| 版本信息和 MCP 配置 | `--agent-setup` 输出接入教程，`--skill-dir` 定位 Skill，`--mcp-config stdio` 或 `--codex-config stdio` 生成标准动态配置 | `kit info` | — | `GET /health` | 底栏引擎状态 → 接入 AI 助手 · Skill 与 MCP | [MCP 服务接入配置](guide/automation/mcp-integration.md) |
| 运行环境预检 | 检查数值求解栈与 `lceda-pro` CLI 可用性及最低版本 | `kit doctor` | `eprjphys_kit_doctor` | `GET /api/v1/diagnostics` | 引擎管理弹窗 | [`README.md`](../README.md) |
| 解析 vs FVM 自检标定 | 运行内置 1 oz 铜条解析解与 FVM 数值解对照基准 | `kit benchmark` | `eprjphys_kit_benchmark` | — | — | — |
| 耗时 JSONL 聚合与跨版本对比 | 聚合或 `--compare --table` 对比 schema v1 单调时钟耗时日志 | `kit timing` | — | — | — | [`README.md`](../README.md) |

---

## 二、JLC EDA 扩展 UI 工作区与入口总览

扩展入口注册于 [`jlc-extension/extension.json`](../jlc-extension/extension.json)，UI 源码位于 [`jlc-extension/iframe/src/`](../jlc-extension/iframe/src/)。

### 1. 宿主顶部菜单（`EXTENSION_ACTIONS`）

| 菜单项 | 注册函数 ID | 作用 |
| --- | --- | --- |
| EprjPhys → 打开电热与回流预检面板 | `eprjphysWorkbenchReveal` | 打开主工作台 iframe 面板 |

### 2. 工作台导航结构

| 入口 | 快捷键 | 类型 | 核心能力 |
| --- | --- | --- | --- |
| **物理**（`physics`） | `Alt+1` | 主工作区 | 压降/电流密度/温度场图切换；问题总览、全板电源、压降与载流、过孔载流、地平面跨分割、阻抗与差分、缝合地过孔 7 个页签；过孔分流试算、走线加宽 What-If、四步缝合与扇出、完整性弹窗、引脚表导出 |
| **审查**（`review`） | `Alt+2` | 主工作区 | 2D Canvas 可视化 PCB Diff（Overlay / Swipe / Blink / Side-by-Side）、BOM/布局/网表变更清单、ECN 风险分级与物理回归归因、ECN CSV 导出 |
| **签核**（`signoff`） | `Alt+3` | 主工作区 | 多阶段只读硬件签核流水线（S0–S5）、3D 实体干涉核验、`padcheck` / `assertions` 阻断项定位联动、Markdown / JSON 报告下载 |
| **版本**（`versions`） | `Alt+4` | 主工作区 | 硬件版本库初始化、快照提交、提交时间线、分支与不可变发布标签、排他文件锁租约 |
| **趋势**（`analytics`） | `Alt+5` | 主工作区 | 基于 `ledger.jsonl` 的历史 QoR 与签核指标趋势曲线 |
| **地回流**（`gndWorkbench`） | `Alt+6` | 独立全宽工作台 | 攻击源注入 / 敏感端探针 / 地孔与去耦管理、频率与相位动画场图、2×2 四组联动曲线（分流交越、阻抗谐振、噪声与 `t_r` 扫描、空间剖面）、耦合矩阵与加孔/换值试算 |
| **拓扑**（`topologyWorkbench`） | `Alt+7` | 独立全宽工作台 | 全板总览 / 电源树 / 数据流级联 / 时钟与晶振 / 通路寻路、器件目录检索、线束合并与分组折叠、小地图导航、EDA 交叉定位、Markdown / CSV / JSON 导出 |
| **规则**（`rulesModal`） | 导航底栏 | 全局配置弹窗 | 规则管理、电源与温升、阻抗与回流、过孔与净空、拓扑样式预设配置及导入导出 |
| **引擎管理**（`engine`） | 状态栏 | 运维弹窗 | 本地引擎状态、启停、诊断信息与缓存清理 |
| **对象检查器**（`edsInspector`） | 右侧栏 | 联动面板 | 随当前工作区与选中对象联动展示详细属性与定位操作 |

---

## 三、工程分发与安全能力（非交互命令层）

| 能力 | 说明 | 位置 / 入口 | 专题文档 |
| --- | --- | --- | --- |
| 本地缓存与 VCS 仓库加密 | 使用每会话密钥对本地板卡缓存与 VCS Vault 落盘加密 | `src/eprjphys/server/` & `src/eprjphys/vcs/` | [`README.md`](../README.md) |
| 架构与仓库卫生静态守卫 | 分层依赖 AST 检查、布局白名单与反污染检查、EDS UI 规范检查、命名策略检查 | `scripts/check_*.py`<br>`tests/test_naming_policy.py` | [布局检查](../scripts/check_layout.py) |

---

## 四、盘点发现的文档漂移与后续维护建议

本次全量盘点发现以下存量文档尚未与 `src/eprjphys/naming.py`（71 个命令）完全对齐：

1. [`README.md`](../README.md#L102-L116) 中的命令总表尚未同步部分较新命令（如 `board readiness` / `pinout` / `topology`、`intent import`、`power via-study` / `pdntarget` / `zprofile` / `margins` / `crosstalk`、`signal impedance-tolerance` / `xtalk` / `netlist` / `gndnoise` / `loopstudy` 以及 `ci pads|dfm|collision|assertions|electrical`）。

### 建议的持续维护闭环

1. **自动化漂移守卫**：新增 `scripts/check_feature_catalog.py`（并纳入 `pytest` / CI），校验 `naming.COMMANDS` 中的每个命令均出现在 `docs/feature-catalog.md` 中，防止后续新增功能遗漏登记。
2. **维护功能名录**：维护者在合并功能变更时核对受影响的条目，补充示例与文档链接。
3. **同步存量总表**：精简或同步 [`README.md`](../README.md) 与 [`skills/eprjphys/SKILL.md`](../skills/eprjphys/SKILL.md)，将详细全量清单统一指向本文件。

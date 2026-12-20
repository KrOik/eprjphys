# 大工程多板选板、网格分区检索与结果切片

面向单板与多板复杂硬件工程，在不加载整板原始几何与超大报告全文的前提下，以紧凑列投影、标准分页游标（`cursor` / `nextCursor`）与原生 MCP 资源切片（`eprjphys://...`）完成多板身份定位、网格密度巡检、局部障碍统计、原理图与实体 PCB 网表一致性核查及高精度数值提取。

## 视觉定位与精确测量

首次查看已同步板卡用 eprjphys_board_validate，默认返回原生 PNG、当前层和布局坐标表。重复数值检查用 include_image=false。使用 eprjphys_board_inspect(board_ref, view="layout", refs=["U1"]) 放大指定位号，也可传 layer、nets 和 bbox_mm=[xmin,ymin,xmax,ymax]。一次只看一层，跨层检查要切层。图片坐标以左上为原点，center_x_px 与 center_y_px 对应封装包围框中心。origin_x_mm 与 origin_y_mm 是器件放置原点，Y 向上。总览最多列出 40 个器件，局部最多列出 32 个焊盘。用 view=pads、features 或 pad pairs 验证精确距离、间隙和连接，禁止从截图估算签核值。

## 能力定位与工程意义

- **多板精确选板与低开销空间索引**：仅读取已保存工程文件，支持在多 PCB 文档工程中按一基序号绑定唯一目标板快照句柄（`board_ref`），通过分块网格、器件目录、网络规模、有效板框与空间覆盖率视图，快速建立全板物理布局地图。
- **原理图线索与实体板网表交叉核验**：以实体保存 PCB 几何作为一切物理测量的唯一准绳（原理图图页仅作检索线索，绝不凭图页改动或臆断 PCB 端点连接），自动对齐并揭示原理图网络与实体焊盘网络之间的失配、重名或未连接缺口。
- **摘要定位与 MCP 原生资源切片分离**：默认返回高信息密度摘要，超出内联预算的完整结果自动存入制品库并返回 `resource_uri`（`eprjphys://artifacts/{artifact_id}`），配合标准分页游标（`cursor` / `nextCursor` 及 `offset` / `limit`）与 `resources/read` JSON Pointer 切片，避免上下文被冗长坐标表撑爆，同时杜绝模型心算几何距离或误用截断文本。

## 调用方式与结构化字段

`eprjphys_board_inspect` 与 `eprjphys_board_pinout`（连同 `eprjphys_power_resistance` 及原生 `eprjphys://` 资源读取）同时包含在轻量 `pcb-probes` 档位与完整 `standard` 档位中，对应 CLI 命令 `eprjphys board inspect` 与 `eprjphys board pinout`。

### 1. 多板选板与 PCB 多视图空间检索域（`eprjphys_board_inspect`）

- **板卡与快照定位域**：首次读取传入 `board_path`；多板工程必须先查 `view="boards"` 核实各板名称与从 1 开始的 `pcb_index`，再传入 `board_path` 与 `pcb_index` 选定目标板，后续调用统一复用返回的 `board_ref`（相同板名、位号或内部编号均不能证明是同一块板）。
- **选择一种调用方式**。查目录或图像时指定 `view`。局部测量与虚拟移动时省略 `view`，用 `pairs`、`moves` 和必要的 `refs`，不要混入目录过滤器。前后对照字段用于局部测量。
- **多视图目录与框选结构域（`view` 枚举）**：
  - `layout` 用于绘图，按需指定 `refs`、`nets`、`layer` 和 `bbox_mm`，无需传分页字段。
  - `boards`：列出工程归档内全部 PCB 文档名称与对应 `pcb_index`。
  - `tiles`：配合分块边长 `tile_mm` 按网格统计全板各分区的器件与要素分布；未定位目标区域时优先扫描该视图，可直接取目标行前四项边界值作为后续局部查询的 `bbox_mm`。
  - `catalog`：检索器件位号、封装名称、贴装面、锚点坐标与旋转角度（窗口过滤按器件锚点判定，跨窗大器件须按位号补查完整封装）。
  - `nets`：统计全板各电气网络的焊盘与导电要素规模。
  - `pads`：核查实体焊盘导电状态与网络归属；`refs`（提取指定器件全部焊盘）与 `pad_names`（精确引脚列表）取并集匹配，再叠加 `nets`、`layer`、`bbox_mm`、`search` 过滤（窗口按焊盘中心判定；未找到的精确引脚按传入零基顺序记录于 `missing_pad_indices`；CLI 可重复 `--ref`、`--pad`）。收齐目标端点后，去掉 `view` 并向同一工具传入 `board_ref` 与 `pairs` 直接读取 `baseline.pairs` 内的 `distance_mm`，严禁人工心算坐标差（详见[焊盘测量](pad-measurements.md)）。
  - `outline`：读取板框几何轮廓环，首环（环 0）为板外边界，其余环为板内机械挖空区域。
  - `space`：评估全板或 `bbox_mm` 指定窗口内各贴装面的器件凸包占用率；传入 `include_feature_counts=true`（CLI `--include-feature-counts`）与精简列投影（如 `layer`、`coverage_pct`）时，单次调用即可同时获得覆盖率与窗口内各类几何要素总数，无需逐类翻页计数。
  - `features`：配合必填闭合矩形 `bbox_mm`（左下至右上毫米坐标，包含触边及锚点在窗外的相交对象）、要素类别 `kinds`（`hull` 器件凸包、`pad` 焊盘、`track` 走线、`via` 过孔、`fill` 实际铺铜、`keepout` 禁布区；CLI 可重复 `--kind`）以及单层过滤 `layer`（多层跨层属性展示于返回列 `layers`）检索局部保存几何；按需经 `columns` 选读 `kind`、`index`、`net`、`bounds_mm`、`layers`、`refdes`、`pad`、`conductive`、`xy_mm`、`start_mm`、`end_mm`、`width_mm`、`drill_mm`、`pad_mm`、`prohibit_types`。只按单一网络或单个器件过滤会漏掉异网障碍，排查局部净空时应放开网络限制。

### 2. 原理图引脚检索与网表一致性对照域（`eprjphys_board_pinout`）

- **视图与检索过滤域**：传入 `board_path`（或已选定单板的 `board_ref`，此时 `source_kind` 为 `selected_pcb`，仅返回该实体板对应引脚）；先查 `view="pages"` 获取图页目录，将首列图页名称原样传入 `pages`（同名页带编号区分，CLI `--page`），再按 `view` 切换 `parts`、`nets` 或 `pins`，配合 `designators`、`nets`、`net_class`、`search`、`include_unconnected` 精确过滤。
- **原理图与实体板核对开关**：`include_pcb_parity` 默认开启以并列对照原理图网络 `sheet_net` 与实体板导电网络 `pcb_net`；仅需浏览纯图页信息时可设为假（CLI `--no-pcb-parity`）。

### 3. 小页短列投影与标准游标续页域

- **按列投影控制域**：通过 `columns`（CLI 重复 `--column`）仅请求当前任务必需的短列集合，按返回 `columns` 顺序解析 `rows`；列投影只裁剪输出字段，不改变底层匹配范围与排序；PCB 目录和图页的分页大小统一用 `limit`，默认小页返回并在触及字节上限时提前分页。
- **标准游标续页协议（`cursor` / `nextCursor` 与 `offset` / `limit`）**：当响应返回非空 `nextCursor`（或 `page.next_offset`）时，保持同一 `board_ref` 与筛选条件并将 `nextCursor` 传给 `cursor`（或将下一页偏移量传给 `offset`）续读，直至 `nextCursor` 为空时结束；若底层工程文件发生变更或句柄过期，必须丢弃前序部分结果，用原始路径与筛选条件重新从头读取。

### 4. 测量与仿真大结果 MCP 资源切片域（`resources/read`）

- 默认 `response_detail="compact"`。超过 24,000 个字符后，先读摘要和 `resource_uri`。只需一个字段时，在 `eprjphys://artifacts/{artifact_id}` 后追加 `/slice/preview/components/0/pads` 等 JSON Pointer 路径。
- 需要顺序续读时追加 `/chunk/0/4096`，按 `next_uri` 前进。没有原生资源功能的标准客户端可用 `eprjphys_kit_artifact`，传 `artifact_id` 和返回的 `next_offset` 作为下一次 `offset`。不要自己推算偏移。拿到所需信息就停止。须做完整解析时在客户端拼接所有 `text` 后再解码。`pcb-probes` 仅提供资源续读。
- **板卡与系统内置资源域**：对任意已缓存的 `board_ref`，可直接通过 `resources/read` 访问 `eprjphys://boards/{board_ref}/summary`（叠层、器件/焊盘/过孔/走线计数与网络摘要）与 `eprjphys://boards/{board_ref}/nets/{net_name}`（单网焊盘/过孔/走线几何切片），以及 `eprjphys://peers/online`（在线嘉立创 EDA 面板状态）与 `eprjphys://system/status`（守护进程 ABI 指纹、活跃工具集与 RED 监控指标）。CLI 管道下可配合 `--full` 输出 UTF-8 JSON 供本机脚本或 `ConvertFrom-Json` / Python `json` 精确取数（Windows PowerShell 旧版管道传输中文前须先将控制台输入输出编码统一设为无 BOM 的 UTF-8，避免字节损坏）。

## 指标参数与可信边界解读

- **`coverage_pct` 与 `overlap_excess_mm2` 的物理空间边界**：`space` 视图将统计窗口裁剪至有效板框内部（若工程缺失闭合板框则标记 `unclipped_window`），逐贴装面裁剪所有相交器件凸包（包含跨窗器件与未贴装 DNP 占位封装）。`coverage_pct` 为窗口内器件凸包**并集面积**占有效板内窗口面积的百分比；`overlap_excess_mm2` 为各相交凸包面积总和减去并集面积，量化同面封装包络相互交叠的余量。由于 `keepout` 禁布区、过孔、走线与铺铜独立存在于导电/规则层，**绝不能用窗口面积直接减去凸包面积来估算剩余可用布线面积**；即便某面 `coverage_pct` 为零，窗口内仍可能被密集过孔阵、大铜皮或禁布区占满。
- **`feature_counts`、跨窗去重与改版编号漂移**：在闭合矩形作用域（`feature_scope` 为 `closed_bbox_xy`）下，`feature_counts` 精确汇总与窗口相交（含边界接触及板框外延伸部分）的 `hull`、`pad`、`via`、`track`、`fill`、`keepout` 数量；阅读时须同步留意全板 `omitted_board_features` 与 `summary.excluded_pad_records` 提示的未建模或排除焊盘记录。同一快照内跨多个查询窗口的同一几何对象可按 `kind` 与 `index` 去重，但**每次改板保存后几何要素的 `index` 编号可能重新洗牌**，跨版本核验严禁凭旧 `index` 断言同一走线。
- **`sheet_net` 与 `pcb_net` 失配及焊盘导电状态码**：当 `pin_scope` 显示 `per_page` 时，代表同一位号与引脚号跨多张原理图页出现，须逐页核实；单板含核对数据时图页筛选基于 `sheet_net`，但一切物理连接与阻抗/压降求解均以 `pcb_net` 为准。若 `pcb_net` 为空或与 `sheet_net` 不符，须结合 `pads` 视图的 `status` 甄别：`ambiguous` 代表重名引脚无法唯一绑定，`unresolved` 代表缺封装几何或网表悬空，`nonconductive` 代表无铜机械定位孔（仅参与机械净距检查，不可作为电气激励端口）。
- **`clipped_text` 与空缺字段数据完整性红线**：当分页摘要标记 `page.clipped_text` 为真或列出 `clipped_fields` 时，表明单元格长文本或列标题已被截短，**严禁复制截短字符串作为后续网络名或引脚参数**，必须保持同一 `board_ref` 与筛选条件、指定对应行 `offset` 加 `limit=1` 与 `response_detail="full"` 单行取回完整原文；读取制品资源切片（`eprjphys://artifacts/{artifact_id}/slice/{json_pointer}`）遇到缺失键时，须核对顶层 `top_level_keys` 或父对象结构，绝不能将空缺项当作数值零。

## Layout 与仿真优化方向

- **两步法锁定版图高拥塞瓶颈区**：
  1. 先对整板运行 `view="tiles"` 分区扫描，快速识别器件锚点与焊盘高度集中的高密度网格；
  2. 对热点网格传入 `bbox_mm` 调用带 `include_feature_counts=true` 的 `view="space"`，横向对比顶层与底层的 `coverage_pct`、`overlap_excess_mm2` 以及 `via`、`track`、`keepout` 计数。若表层 `coverage_pct` 高企且伴随大量 `via`，说明器件密集贴装叠加垂直换层过孔簇正在把内层电源与参考地平面切割成高阻窄桥，是诱发直流压降热点与回流绕行的首要根源。
- **器件分面疏解与高频去耦环带预留**：当主控或大功率芯片四周表层高度拥塞时，对照同窗口背面的 `space` 覆盖率、`outline` 挖空槽边界及装配限高约束，将低频上下拉电阻、指示灯支路或次要慢速外设器件外移至低密度网格或背面空闲区，优先为主控电源与地引脚根部腾出紧凑贴装窗口以就近布置高频去耦电容（具体摆放旋转与净距预演衔接[焊盘测量](pad-measurements.md)）。
- **规划低阻扇出走廊与过孔排布通道**：利用 `view="features"` 检索拥塞区周边的异网 `via`、`fill` 与 `keepout` 空间分布，避开禁布区与密集排孔死墙，为高速差分总线开辟连续无跨分割的出线走廊，并为大电流电源铺铜留出未被过孔阵截断的主干导流通道（发现细颈隐患时衔接[局部铜颈与搭桥补强](copper-neck-strap.md)）。
- **改板与仿真前的网表一致性清零**：在进入[物理复核](physical-review.md)或[整轨压降与电热分析](dc-ir-drop.md)之前，先用 `eprjphys_board_pinout`（开启 `include_pcb_parity`）配合 `view="pads"` 排查关键供电轨与高速接口引脚，提前消灭原理图修改未导入 PCB、封装脚号镜像颠倒或 `unresolved` 悬空焊盘等底层拓扑错误。

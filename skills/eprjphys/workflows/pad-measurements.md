# 器件位姿内存预演、焊盘对几何测量与改后落点核验

在零落盘、不触碰原工程文件的前提下，对已保存 PCB 上的器件执行平移、旋转或目标绝对位姿内存几何预演，精确量化关键焊盘对的中心距、边缘投影净距、拓扑引线交叉数、已保存铜面导通路径与同面封装包络干涉，并在工程师实际改板保存后单次对照核验落点偏差与铜路收敛效果。

## 能力定位与工程意义

- **零风险位姿试摆与几何干涉筛查**：在实际移动 EDA 器件前，内存试算单个或成组器件的相对旋转平移及绝对坐标位姿，提前暴露同面器件凸包碰撞、板边/挖空槽越界、禁布区侵入及异网铜皮接触风险。
- **去耦与高速连接回路几何量化**：直接计算供电焊盘对与回流焊盘对的精确中心距、焊盘边缘投影净距、拓扑连线交叉次数以及真实保存铜面上的导通路径长度与换层情况，消除模型手算坐标误差。
- **改板保存后单次双版本几何与位姿闭环核验**：支持在同一调用内同时读入改前与改后两份已保存快照并附上原定移动计划，一次性产出几何增量与“实际位姿减计划位姿”残差报告，并与固定端点直流铜阻复核无缝衔接。

## 调用方式与结构化字段

核心几何预演与测量由 `eprjphys_board_neighborhood`（CLI `eprjphys board neighborhood`）承载，保存后直流铜阻对照衔接 `eprjphys_power_resistance`（详见[固定端点直流](fixed-port-dc.md)），超预算明细抽取使用标准 MCP `resources/read`（`eprjphys://artifacts/{artifact_id}/slice/{json_pointer}`）。多板工程首次须按[分区检索](pcb-queries.md)通过 `view="boards"` 与 `pcb_index` 选板并复用 `board_ref`。

### 1. 实体焊盘核实与测量对绑定域

- **前置焊盘导电核实**：正式测量前先调用 `eprjphys_board_neighborhood` 的 `view="pads"`，传入相关器件位号列表 `refs` 与芯片目标引脚列表 `pad_names`，选读 `pad`、`net`、`status` 列，严格按实体板导电网络配对（例如去耦电容供电端与回流端须分别核实并配对主控芯片对应的电源脚与地脚，切勿轻信原理图引脚顺序）。
- **端点对测量域（调用时省略 `view` 字段）**：
  - `refs`：仅查看指定器件当前保存位置周边的邻域要素与间隙；
  - `pairs`：由 `from_pad` 与 `to_pad` 构成的精确引脚对数组（拒绝重名或存在歧义的焊盘标识）；
  - `include_routes`：置为真时，在已保存铜面连接图上追踪每一组 `pairs` 的真实导通铜路径长度与换层节点；
  - `radius_mm`、`clearance_mm`、`limit`：分别控制邻域搜索半径、几何净距筛查阈值与单器件单类别返回条数上限。

### 2. 器件相对变换与绝对位姿内存预演域（`moves`）

在同一请求中同时传入 `board_ref`、`moves` 与 `pairs`（省略 `view`），单次调用即可同时获得当前保存基线（`baseline`）与试摆预览（`preview`），无需分两次查询。`moves` 数组内每项绑定唯一 `refdes`（同一位号不可重复出现，且相对变换字段与绝对位姿字段不可混用）：

- **相对旋转与平移字段**：`about`（旋转中心所参考的已保存器件位号，省略时绕该器件自身原保存锚点）、`rotate_deg`（逆时针旋转角度，单位度）、`dx_mm`、`dy_mm`（旋转完成后沿板坐标系的平移毫米数，板坐标 +Y 轴向上）。每次试算均从已保存基线位置起算；多器件成组刚体变换时，对组内每个位号传入相同的 `about`、`rotate_deg`、`dx_mm` 与 `dy_mm`。
- **绝对目标位姿字段**：`pose_mm` 或 `pose_mil`（三元数值数组，依次表示器件锚点目标横坐标 X、纵坐标 Y 与绝对逆时针角度；CLI 对应 `--pose-mm` 或 `--pose-mil`）。
- **向原生编辑器交接位姿切片**：需要把确认后的预览位姿交给工程师或原生工具落地时，结合 `response_detail="full"`（或对超预算转存制品通过 `resources/read` 读取 `eprjphys://artifacts/{artifact_id}/slice/baseline/components` 与 `.../slice/preview/components`）提取 `refdes`、`component_id`、`pose_mil` 字段；先用基线读数与宿主编辑器核对当前板卡、原点、角度正方向与单位制（此处的 mil 值基于板全局坐标换算，不可直接套入局部相对坐标系，且 `component_id` 仅在当前版本有效，保存后一律按位号与引脚复核）。

### 3. 改板保存后双版本单次对照与响应切片域

- **双板单次输入字段**：已持有两版句柄时在同一调用中同传 `board_ref` 与 `after_board_ref`；刚核实完两份文件 `view="boards"` 目录时，直接同传 `board_path`、`pcb_index`、`after_board_path`、`after_pcb_index`（单板工程可省序号）及同一组 `pairs` 与 `include_routes=true`。**几何对照与直流电阻对照均须在各自工具内一次调用完成**，严禁分两次单板运行再人工相减（否则会丢失网络变更校验、网格收敛性检验与增减方向反转告警）。
- **计划落点回读核验字段**：当存在明确挪件计划时，在双版本对照调用中原样附上最初的 `moves` 数组；此时工具不再做虚拟移动，而是自动对比新保存板实际器件位姿与计划目标位姿，生成 `summary.pose_check`。
- **响应粒度与按需资源切片域**：默认省略 `response_detail` 可在紧凑摘要中同时获得 `baseline`、`after` 与 `delta`（增量始终定义为新保存板减旧保存板）；仅关注变化量时传 `response_detail="changes"`（CLI `--changes-only`，按 `pair_order` 或 `ports` 对齐，增量均相对本次基线不可跨次累加）；当大响应超出内联预算自动转存并返回 `resource_uri` 时，通过 `resources/read` 访问 `eprjphys://artifacts/{artifact_id}/slice/{json_pointer}` 按需读取具体子树。

## 指标参数与可信边界解读

- **`distance_mm`、`projected_gap_mm` 与 `crossing_count` 的几何含义**：对比 `baseline.pairs` 与 `preview.pairs` 时，`distance_mm` 度量两焊盘中心的直线距离；`projected_gap_mm` 度量两焊盘铜皮外轮廓之间的最短投影边距，直接反映器件贴近程度与扇出打孔余量；`crossing_count` 统计所测焊盘对直线段之间的内部拓扑交叉数，用于识别供电与回流引线是否相互拧绕阻挡，**但不能由 `crossing_count` 推断实际走线所需过孔数**。直线距离缩短只是一条几何前置线索，不能直接等同于高频阻抗达标。
- **`copper_path.length_mm` 与稀疏图上界边界**：开启 `include_routes=true` 后，工具在**已保存实体铜面**上追踪端点对导通路径长度与换层数；若返回标记 `sparse=true`，代表大面积铺铜采用了稀疏网格图近似，所得路径长度为保守上界估计。前后两版接点计数相同不能证明实际走线拓扑相同；当后一阶段标记 `pair_keys="baseline"` 时，应按基线同行顺序对齐端点与网络。
- **`hull_overlaps`（二维凸包重叠与真实电气短路的严格区分）**：`summary.preview` 中的 `hull_overlaps` 与 `overlap_pairs`（摘要最多列举两对，完整列表经切片读取）仅统计**同一贴装面器件二维外包络凸包**的相交对数（配合 `neighbors`、`edge` 核对相邻器件间隙、板边及内部挖空槽距离，若存在 `unresolved_hull_count` 或 `omitted_features` 须如实披露几何缺口）。**二维封装包络相交或 `nearby` 中出现器件投影下穿走线（如贴片电容本体下方走线）绝不等同于电气短路**，实际是否合规必须依据真实焊盘铜形、钻孔、导体层别、禁布区、阻焊绝缘与三维装配高度综合核验；敏感信号耦合另按[物理复核](physical-review.md)评估。
- **`copper_flags`、`keepout_intersections`、`lost_contacts` 与内存冻结铜皮边界**：`moves` 虚拟预览阶段**冻结原板已有走线与铺铜**，不会自动重布线或重灌铺铜。因此预览中出现的 `lost_contacts`（移位后焊盘脱离原连接铜皮）、`copper_flags`（新焊盘落点触碰原板异网或未分配铜面）与 `keepout_intersections`（触碰禁布区）仅按 `clearance_mm` 提供筛查提示：预览无告警不代表已改善电气性能或通过宿主 DRC，而移件引起的 `lost_contacts` 需在实际改板重连走线并重新铺铜后方能消除。
- **`pose_check` 位姿残差与双档网格直流复核边界**：在改后双板对照中，`summary.pose_check` 按 `columns` 与 `rows` 呈现各目标器件的实测减计划位移与角度残差，并由 `pose_check.parts` 下的 `pad_exceptions` 揭示焊盘局部偏移、层别或网络变更及无法配对的异常焊盘（验收公差由工程规范给定，单凭 `board_changed=true` 不能证明预定移件动作已到位）。完成重布线与重铺铜后，将同一组 `pairs` 传入 `eprjphys_power_resistance` 并配置原网格 `dx_mm` 与加密复核网格 `check_dx_mm`：同温度同电流下等效铜阻 `resistance_mohm` 越低越优，但若 `mesh_check` 显示粗细网格增减方向反转或 `grid_shift_exceeds_delta`（网格离散漂移大于版本间差值），必须暂缓下改善结论；`unresolved` 未连通项绝不计为零电阻，且还须关注 `cases_with_excluded_net_pads`、`excluded_net_pads` 与 `excluded_pad_records`（三者口径不同不可相加），高频去耦效果另需频域验证（参见[去耦电容选型与安装电感](decoupling-mlcc.md)）。

## Layout 与仿真优化方向

- **通过旋转与换面归零供电/回流引线交叉（`crossing_count` 归零）**：当去耦电容、滤波网络或连接器终端的供电焊盘对与地回流焊盘对呈现非零 `crossing_count` 时，表层出线必然相互阻挡，迫使电源或地线打过孔绕远并显著抬升回路寄生电感。应在 `moves` 中预演 90°、180° 旋转或切换顶底贴装面，使器件电源焊盘正对负载电源引脚、接地焊盘正对负载地引脚，在布线前从源头消除拓扑交叉。
- **同步压缩去耦双端回路周长而非单边贴近**：衡量去耦电容摆位优劣时，必须同时审视供电焊盘对与回流焊盘对的 `distance_mm` 与 `projected_gap_mm` 之和，避免把电源端紧贴芯片引脚却把接地端朝外甩远。优先在同面紧贴芯片引脚对称短宽直连；若表层空间受限移至背面正对引脚区域，应规划紧贴焊盘的成对正反相过孔以最小化层间电流环面积。
- **兼顾贴片装配、返修工具与板边应力安全净距**：在缩短电气距离的同时，利用 `hull_overlaps`、`neighbors`、`edge` 与 `keepout_intersections` 控制工艺余量——消除同面器件凸包碰撞以防贴片干涉与回流焊桥连，在发热芯片或高大连接器周边留足返修烙铁与风枪通道，并将陶瓷电容远离分板高应力板边（或令其长轴平行于板边）及晶振/射频禁布区。
- **挪件落地后的重布线与重铺铜闭环**：内存几何预演选定最优位姿并交由工程师在 EDA 中落实后，必须清理悬空旧铜线、补齐短宽扇出连线并**重新灌注受影响层的电源与地铺铜**，最后用双版本 `include_routes=true` 复核 `copper_path.length_mm` 与换层数，确保几何靠近真正转化为低阻短铜路。

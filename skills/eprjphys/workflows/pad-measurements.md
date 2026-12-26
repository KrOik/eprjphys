# 器件试摆、焊盘测量与实际落点

## 能力定位与工程意义

`eprjphys_board_inspect` 可以在同一板上对照原位与虚拟摆位，也可以读取两个保存版，核实器件实际落点和连通铜路径。前一种比较保留现有走线与铺铜，适合估计出线空间和返工范围。后一种比较能反映重布线、换层和重填造成的变化。

## 调用方式与结构化字段

### 绑定焊盘与邻域

[目录视图](pcb-queries.md)中用 `view=pads`、`refs` 和 `pad_names` 取回 `pad`、`net`、`status`。同网有多个候选焊盘时，按实际源、负载和返回端选择。标识有歧义时，可从封装和原理图核对引脚对应关系。

局部测量请求省略 `view`。`refs` 选择器件，`pairs` 的每项用 `from_pad` 与 `to_pad` 绑定唯一端点。`radius_mm` 控制邻域半径，`clearance_mm` 指定筛查净距，`limit` 限制每类返回条数。`include_routes=true` 可在保存版的同网铜上追踪路径与换层。CLI 对应 `eprjphys board inspect`。

局部测量的 `summary.physical_land_count` 统计参与几何检索的实体焊盘，`excluded_pad_records` 记录未计入的条目数。若目标端点没有返回，可结合 `ambiguous_ref_count` 和封装中的实际导电层，区分位号重复、非铜记录和选板范围的影响。

### 试摆与坐标交接

`moves` 和 `pairs` 一起传入时，`baseline` 与 `preview` 对应同一组端点。每个 `refdes` 在一次试摆中只出现一次，按目标选用相对变换或绝对位置。

| 变换 | 输入与几何含义 |
| --- | --- |
| 相对移动 | `rotate_deg` 绕自身原锚点逆时针旋转，再沿板坐标平移 `dx_mm`、`dy_mm`。Y 轴向上。每次从已保存状态起算。 |
| 成组旋转 | 各项可用相同的 `about` 位号、角度和平移量。共同旋转中心保留组内相对位置，逐件绕自身旋转只改变各自朝向。 |
| 绝对落点 | `pose_mm` 或 `pose_mil` 依次为锚点 X、Y 和绝对角度。CLI 对应 `--pose-mm` 或 `--pose-mil`。 |

候选交给编辑器或[离线副本](../layout/offline-copy.md)时，可从 `response_detail=full` 的 `preview.components` 取实算锚点和角度。封装原点可能偏离几何中心，逐焊盘落点更适合核对单位、旋转中心和镜像关系。

### 对照计划与保存版

原版用 `board_ref`，改版用 `after_board_ref`。也可分别传 `board_path`、`pcb_index` 和 `after_board_path`、`after_pcb_index`。双版请求同时带原 `moves` 时，工具会把改版实际位置与计划目标相减，结果见 `summary.pose_check`。`columns` 和 `rows` 给出残差，`parts` 中的 `pad_exceptions` 可定位个别焊盘异常。

`baseline`、`after` 与 `delta` 分别表示原版、改版和改后减改前。只看差值可用 `response_detail=changes`，需要完整邻域可用 `full` 并按[结果切片](pcb-queries.md#分页和结果切片)读取。

## 指标参数与可信边界解读

- **端点几何**。`distance_mm` 是中心直距，`projected_gap_mm` 是焊盘投影边距。`crossing_count` 统计直连投影的交叉。不同层的投影重叠仍可能有独立可用空间。
- **保存版路径**。`copper_path.length_mm` 表示铜连接图中的路径长度。`sparse=true` 时，稀疏图给出上界估计。尚未布通的端点可比较几何，铜长空值留作未测。
- **装配与接触**。`hull_overlaps` 和 `overlap_pairs` 定位同面凸包相交。结合 `neighbors`、`edge`、`keepout_intersections` 核实本体净距、板边和禁区。`copper_flags` 与 `lost_contacts` 则反映固定铜下的碰铜和失联风险。

## Layout 与仿真优化方向

试摆时可把去程和回程放在同一个 `pairs` 数组里。若一端靠近而另一端绕远，分别比较两端的间隙和折返，再观察返回点是否仍有可用出口。落点残差接近零而实际铜长增加时，可以沿改版的过孔和铺铜缺口追踪绕行。供电连接还可用[固定端点直流](fixed-port-dc.md)区分路径长度和有效截面对损耗的影响。

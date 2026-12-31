# 3.2 查看预检结果

## 3.2.1 定位热图热点

1. 查看顶部完成提示条与 4 张核心电热指标卡：**最大压降**、**峰值电流密度 |J|**、**最高温度 Tmax** 与 **最大温升 ΔT**。

<!-- docs-media:begin id="getting_started_results:step5_kpis" -->
![查看检查完成横幅与 4 张核心电热指标卡](../assets/getting-started/quickstart-step5-kpis.png)
<!-- docs-media:end -->

2. 在 2.5D 热力图左上角切换铜层标签（`顶层`、`GND`、`VCC`、`底层`），在右上角切换 **「压降」**、**「电流密度」** 或 **「温度」** 场量视图，鼠标悬停画布可读取任意坐标的场量数值。

<!-- docs-media:begin id="getting_started_results:step6_heatmap" -->
![切换铜层、场量视图与图元叠加高亮](../assets/getting-started/quickstart-step6-heatmap.png)
<!-- docs-media:end -->

3. 在底部结果表中 **单击** 任意行可在热图高亮对应位置并在右侧 **「检查器」** 展开详细参数；**双击** 任意行或点击 **「定位」** 按钮可在嘉立创 EDA 画布中居中并高亮该图元。

<!-- docs-media:begin id="getting_started_results:step7_locate" -->
![单击查看右侧检查器详情或双击定位至画布热点](../assets/getting-started/quickstart-step7-locate.png)
<!-- docs-media:end -->

## 3.2.2 优化建议

| 核心指标 | 默认阈值（1 oz 预设） | 物理状态分析与优化建议 |
| --- | --- | --- |
| **最大压降（ΔV / %）** | `> 3.0%` 警告 / `> 5.0%` 严重 | 反映供电端至负载端之间的等效铜皮与过孔直流压降偏大。建议定位压降梯度集中区段，评估拓宽主干走线、合并并联供电路径或补充换层载流过孔 |
| **峰值电流密度 `\|J\|`** | `> 65 A/mm²` 警告 / `> 120 A/mm²` 严重 | 反映局部铜箔通流截面偏窄或铺铜通道被反焊盘切割。建议检查热点坐标周边的过孔避让间距，修补细颈铜皮或按整板载流需求评估 `2 oz` 铜厚工艺 |
| **最高温度 `Tmax` / 温升 `ΔT`** | `Tmax > 60 / 85 °C`；`ΔT > 25 / 45 K` | 反映焦耳铜损与器件发热功耗叠加后在局部形成热聚集。建议检查高功耗稳压器与主控芯片周边的铺铜连接面积，评估在散热焊盘区域补充导热过孔阵列 |
| **支路安全承载力** | 低于预期负载电流 | 反映该支路在当前几何尺寸下安全余量偏低。建议查阅支路承载力表中的主导限制因素（压降、电流密度、过孔载流或温升），针对受限环节调整版图 |

## 3.2.3 命令行与导出联动

- **命令行离线分析**：安装后端 Wheel 后可在终端直接分析本地板文件并导出单文件离线交互热图：
  ```powershell
  # 1. 校验板卡叠层与几何结构完整性
  eprjphys board validate daplink.epro2 --pretty

  # 2. 批量初筛全板电源轨
  eprjphys power scan daplink.epro2 --coupled --pretty

  # 3. 求解指定电源轨并导出单文件 HTML 热力图报告
  eprjphys power heatmap daplink.epro2 --net 3V3 --voltage 3.3 --current 0.5 --coupled -o report.html
  ```
- **引脚表导出**：在物理工作区顶栏选择 **「更多 ▾ → 导出引脚表」**（高级版工具栏点击 **「导出引脚表」**），可预览并导出整板器件引脚 CSV 或 JSON 文件，详见 [器件引脚连接表](../interface/pinout-modal.md)。

相关教程 · [3.1 首次物理预检](quickstart.md)

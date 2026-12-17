# 地回流与地孔

1. 用 `eprjphys_signal_coverage` 查换层与回流覆盖，`eprjphys_signal_gndnoise` 传 `identify_only=true` 看可用端口。核对参考点、攻击端、受扰端、参考地、频段和注入条件。端口缺失时不要报告转移阻抗通过。
2. 用 `eprjphys_signal_gndnoise` 扫频定位峰，再用 `eprjphys_signal_loopstudy` 固定同一组端口和采样点比较。先省略编辑取基线。以下是随包 STM32 板上的单频示例。换板时要重新选端口，确认它们在连通铜上。自动识别到悬空端口时应停止排名。

```json
{
  "board_ref":"<board_ref>",
  "config":{
    "gnd_net":"GND","frequency_hz":10000000,"dx_mm":0.5,
    "reference_point":{"layer":"Top Layer","x_mm":6.975,"y_mm":14.63},
    "aggressors":[{"port_id":"a","layer":"Top Layer","x_mm":29.78,"y_mm":14.966}],
    "victims":[{"port_id":"v","layer":"Bottom Layer","x_mm":17.018,"y_mm":8.561}]
  }
}
```

这里分别使用 USB1.1、U1.8、C16.1。单独的回流预览和联合试算采用不同网格构造方式。即使同为 0.5 mm，U1.23 在本例的独立回流网格上与参考点不连通，在联合网格上却连通。这种差异需要核对铜皮、焊盘和网格敏感性。不能由此判定实板断路，不能为了成功求解而放粗网格或偷换用户指定的端口。

3. 在 `config.candidate_vias` 加入 `{"net":"GND","x_mm":14.5,"y_mm":7.5,"drill_mm":0.3,"pad_mm":0.6}` 这样的真实候选。示例位置来自试件，工程板必须先检查两端落铜、板边、内层反焊盘和禁布区。扫频时将单频改成 `frequencies_hz`。联合预算时把孔放到 `config.joint_synthesis.candidates.vias`，用 `ac` 给端口和频率。
4. 比较相同频点的回路阻抗、转移阻抗与峰值位置。峰值下降可能伴随另一频段或受扰端恶化。保留采样范围并报告未建模的返回路径。`REBUILD_REQUIRED` 时停止使用增量预测，要求完整重建。工程师需要知道孔坐标、直径、层跨、具体端口和最差频点，最终复核原生 DRC。

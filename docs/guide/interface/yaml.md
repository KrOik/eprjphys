# 8.5 供电配置文件

## 8.5.1 `power-intent.yaml` 文件结构示例

```yaml
schema_version: 1
ambient_temp_c: 25.0
ground_nets:
  - GND
rails:
  - net: "+5V0"
    nominal_voltage_v: 5.0
    max_current_a: 0.05   # 常规轻载 50 mA；评估对外满载供电工况时可设为 0.30 A
    source_refs: [F1]
    load_refs: [U4]
    decoupling_cap_refs: [C1, C2]
  - net: "+3V3"
    nominal_voltage_v: 3.3
    max_current_a: 0.05   # 常规轻载 50 mA；评估对外满载供电工况时可设为 0.30 A
    source_refs: [U4]
    load_refs: [U1]
    decoupling_cap_refs: [C3, C4, C5, C6]
devices:
  - refdes: "U4"
    dissipation_w: 0.085  # (5.0 - 3.3) V * 0.05 A；满载 300 mA 工况对应 0.51 W
    theta_ja_c_per_w: 65.0
    confirmed: true
  - refdes: "U1"
    dissipation_w: 0.099
    confirmed: true
```

相关教程 · [8.1 查看电源树](power-intent.md)

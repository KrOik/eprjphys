# 整板发热与风冷对比

## 能力定位与工程意义

整板热检可按器件耗散和铜损估算热点板温，比较自然对流与风冷。`eprjphys_power_thermal_catalog` 按位号列出热源。`auto_enable_heat` 表示是否默认计入，`power_source`、`power_basis` 和 `power_confidence` 描述功率来源、依据和可信度。`needs_power_input` 提示缺少功耗。主要热源缺失时，接近环境温度的热图不能代表整机满载。

## 调用方式与结构化字段

### 热源模型

- `dissipation_w` 表示单个器件的总耗散功率，单位 W。多路供电芯片按位号计一次，试算功耗与实际耗散可能不同。
- 已知负载电流时，可按目录的 `current_model` 传 `operating_current_a`。普通单电源负载需要工作电压 `operating_voltage_v`，LDO 使用压差乘实际输出电流加静态损耗，串联通路用有效值电流平方乘 `resistance_ohm`。电流模型缺少参数时可直接指定 W。MOSFET 的电阻模型只估算导通损耗。已知包含开关损耗的总热耗时，`dissipation_w` 可直接表示该值。
- 额定电流、允许上限、铜路压力测试电流和未确认的自动建议不代表实际负载。稳压器、负载开关和磁珠的热源是其自身损耗，把下游负载用电也计入上游会重复计算。
- 显式 `devices` 列表取代默认选择。省略时使用目录中已启用的热源。只算铜损时传空列表并指定 `joule=true`、`net`、实际 `current_a` 和正确的源端、负载端。保持 `joule=false` 即可单独看器件发热。

### 自然对流与风冷参数

命令行和 MCP 使用相同的热模型。下例中 `BOARD` 代表板文件，`REF_A` 和 `REF_B` 代表两个热源位号。功率和环境数值仅用于展示输入格式。两组条件只改变风冷设置。

```text
eprjphys power thermal-catalog BOARD
eprjphys power thermal-solve BOARD --device-powers REF_A=0.0132,REF_B=0.007 --ambient-c 35 --dx-mm 0.5 --out-json natural.json
eprjphys power thermal-solve BOARD --device-powers REF_A=0.0132,REF_B=0.007 --ambient-c 35 --dx-mm 0.5 --airflow 1.5 --out-json forced.json
```

已知电压的器件也可使用 `--device-current REF_A=0.004`。`--config trial.json` 可提供更多参数，同一热源不能在配置和命令行重复指定。MCP 对应 `eprjphys_power_thermal_solve`。

| 条件 | 对应字段 |
| --- | --- |
| 板与热源 | `board_path` 指定板文件，`devices` 的每项用 `refdes` 和 `dissipation_w` 表示位号和功耗，示例分别为 0.0132 W、0.007 W。 |
| 环境与网格 | `ambient_temp_c=35`，`dx_mm=0.5`。 |
| 自然对流与辐射 | `convection=horizontal`，`radiation=true`，`emissivity=0.85`。 |
| 风冷 | `convection=forced`，`airflow=1.5`，`airflow_side="both"` 表示两面通风，`"top"` 表示仅顶面通风。 |

`intent_path` 可从 `PowerIntent.thermal_env` 和 `ambient_temp_c` 继承未覆盖的环境条件。自定义换热系数会覆盖对应面的风速推算值，上下表面的实际换热系数可帮助解释风速变化为何没有带来预期温差。

## 指标参数与可信边界解读

- **功率**。`device_power_w`、`joule_power_w` 和 `total_thermal_power_w` 分别表示器件耗散、铜损和总热功率。可与启用的热源位号及功率来源对照。
- **温度**。`peak_temp_c` 是最高板温，`peak_rise_c` 是相对环境温升，`board_temp_c` 是器件附近板温。相对基准的变化取本次温度减基准温度。
- **可信度**。`boundary_converged`、`feedback_converged` 反映边界与反馈收敛情况，`heat_balance_ok` 和 `heat_balance_error_w` 描述热平衡。`mesh_check` 可提供 `mesh_history`、`mesh_converged`、`mesh_stop_reason`。达到资源上限时，精度核验可能尚未完成。`include_fields=true` 可返回二维场。
- **模型范围**。默认热量在器件覆盖区域内均匀入板，由铜箔横向扩散，经孔壁和介质层间传热。`temperature_kind=board_only` 只表示板温，不能直接与芯片结温上限比较。单个 θJA 无法推导 θJB 和 θJC。`junction_temp_c`、结温裕量与散热片效果的估算依赖相应的封装热模型。

## 工程建议与适用条件

网格、热源面积、导热和辐射条件相同时，两组结果的温差有助于估计风冷收益。是否达到目标取决于具体器件的温度预算。装壳、安装方式和板面风速不确定时，预测热点可作为现场测温的参考位置。

`eprjphys_power_solve` 和 `eprjphys power solve --coupled` 可补充指定电流下的压降、过孔电流或单轨铜损反馈。整板热点试算也可独立使用器件耗散。

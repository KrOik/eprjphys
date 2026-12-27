# 整板发热与风冷对比

## 先确定热源

用户想看热点或风冷效果时，优先使用整板热检。读取 `eprjphys_power_thermal_catalog`，按位号核对器件、`auto_enable_heat`、`power_source`、`power_basis` 和 `power_confidence`。标有 `needs_power_input` 的主要热源缺少功耗。先询问用户实际耗散功率或采用用户同意的试算值，列明尚未计入的器件。不可用空白或接近环境的热图代表整机满载。

- 首选每颗器件自身耗散功率 `dissipation_w`，单位 W。每颗只填一次。多路供电的芯片直接填总热耗。
- 已知负载电流时，可按目录的 `current_model` 传 `operating_current_a`。普通单电源负载需要工作电压 `operating_voltage_v`，LDO 使用压差乘实际输出电流加静态损耗，串联通路用有效值电流平方乘 `resistance_ohm`。缺少参数时直接用 W。MOSFET 的开关损耗要计入用户给出的总热耗。
- 额定电流、允许上限、铜路压力测试电流和未确认的自动建议不代表实际负载。稳压器、负载开关、磁珠等只分配自身损耗。下游的用电功率不能在上游重复计热。
- 显式 `devices` 列表取代默认选择。省略时使用目录中已启用的热源。只算铜损时传空列表并指定 `joule=true`、`net`、实际 `current_a` 和正确的源端、负载端。保持 `joule=false` 即可单独看器件发热。

## 运行与比较

命令行和 MCP 共用同一套整板热检参数。下例的位号及功耗对应内置教学板，文件名替换为实际工程路径。两次计算仅改变风冷。

```text
eprjphys power thermal-catalog board.epro2
eprjphys power thermal-solve board.epro2 --device-powers U1=0.0132,LDO1=0.007 --ambient-c 35 --dx-mm 0.5 --out-json natural.json
eprjphys power thermal-solve board.epro2 --device-powers U1=0.0132,LDO1=0.007 --ambient-c 35 --dx-mm 0.5 --airflow 1.5 --out-json forced.json
```

已知电压的器件也可以使用 `--device-current U1=0.004`。更多参数通过 `--config trial.json` 传入，不能同时在配置和命令行重复指定热源。MCP 使用 `eprjphys_power_thermal_solve`，以下是同一自然对流算例的参数。

```json
{
  "board_path": "board.epro2",
  "ambient_temp_c": 35,
  "dx_mm": 0.5,
  "convection": "horizontal",
  "radiation": true,
  "emissivity": 0.85,
  "devices": [
    {"refdes": "U1", "dissipation_w": 0.0132},
    {"refdes": "LDO1", "dissipation_w": 0.007}
  ]
}
```

第二次将 `convection` 改为 `forced`，增加 `airflow=1.5`、`airflow_side="both"`。如只有顶面通风，改用 `"top"`。提供 `intent_path` 时，未覆盖的环境条件继承自 `PowerIntent.thermal_env` 和 `ambient_temp_c`。保持网格、热源面积、导热和辐射条件一致，检查实际使用的上下表面换热系数。自定义换热系数会覆盖对应面的风速推算值。

## 交付结果

1. 列出环境、散热方式、启用的位号和功率来源。分别报告 `device_power_w`、`joule_power_w` 和 `total_thermal_power_w`。
2. 报告最高板温 `peak_temp_c`、相对环境温升 `peak_rise_c`、关键器件附近板温 `board_temp_c` 及对比基准的变化。基准变化等于本次绝对温度减基准绝对温度。
3. 核对 `boundary_converged`、`feedback_converged`、`heat_balance_ok` 和 `heat_balance_error_w`。必要时开启 `mesh_check` 并给出 `mesh_history`、`mesh_converged`、`mesh_stop_reason`。达到资源上限时标明未完成的精度核验。需要二维场时显式传 `include_fields=true`。
4. 默认在器件覆盖区域内均匀入板，铜箔横向扩散，过孔和介质层间传热。`temperature_kind=board_only` 只支持板温判断。单个 θJA 无法推导 θJB 和 θJC。仅在有依据的双热阻模型下讨论 `junction_temp_c`、结温裕量和散热片。板温与芯片结温限制不可直接比较。
5. 根据用户给出的温度目标和加风前后的实际温差解释是否值得加风。缺少目标时给出条件判断。板上风速、装壳和安装方式不确定时，明确现场需要测温确认的点。

需要压降、过孔电流或单轨铜损反馈时，可另用 `eprjphys_power_solve` 或 `eprjphys power solve --coupled`，说明该轨采用的电流及其用途。仅做整板热点试算无需先求电源树。

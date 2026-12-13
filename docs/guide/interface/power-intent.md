# 供电与负载配置（power-intent.yaml）

> 明确指定每条电源轨的供电端、用电端、负载电流与芯片发热功耗，让压降、温升与签核结果可复现。

## 功能简介

仅凭 PCB 几何无法确定每颗芯片的实际工作电流与封装功耗。EprjPhys 通过声明式文件 **`power-intent.yaml`** 记录电源轨工况与器件功耗：

- **快速排查阶段**：系统可根据封装与连接关系自动推断源/载角色并标记 `confirmed: false`；
- **正式评审与 CI 签核阶段**：建议在界面中核对并保存 `power-intent.yaml`，让扩展、CLI、MCP 与 CI 流水线共享同一套确定性边界条件。

## 功能入口

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面** | `物理工作区（Alt+1）→ 顶部参数栏 → 供电与负载 ▾` | 可视化编辑源/载角色与器件功耗 |
| **CLI（生成草稿）** | `eprjphys intent draft <板文件> -o power-intent.yaml` | 自动推断并生成草稿 |
| **CLI（导入模型）** | `eprjphys intent hydrate <板文件>` | 导入电源树与 MLCC/无源寄生模型 |
| **MCP 工具** | `eprjphys_intent_draft` · `eprjphys_intent_glance` · `eprjphys_intent_amend` · `eprjphys_intent_hydrate` | 供 AI Agent 读取与修订意图 |

## 操作步骤

### 第一步：展开「供电与负载」抽屉

1. 进入 **「物理」** 工作区（`Alt+1`）并选择目标电源网络（如 `+5V` 或 `3V3`）。
2. 点击顶部参数栏中的 **「供电与负载 ▾」**。

### 第二步：核对供电端与用电端

1. 在 **「供电端与用电端（当前网络）」** 列表中查看每个器件的角色标签。
2. 点击器件行在 **源（供电端）/ 载（用电端）/ 略（忽略）** 之间切换，按需填写各负载的电流或权重。
3. 如需还原自动识别结果，可点击 **「恢复自动识别」**。

### 第三步：补充器件发热功耗并保存

1. 在 **「器件发热功耗列表 (W)」** 中点击 **「+ 添加器件」**，填写高功耗芯片（如 LDO、DCDC、MCU）的位号与封装功耗（W）。
2. 点击 **「保存 power-intent.yaml」** 持久化到工程目录；后续点击 **「同步并检查」** 会自动加载该配置。

## `power-intent.yaml` 文件示例

```yaml
schema_version: 1
ambient_temp_c: 25.0
ground_nets:
  - GND
rails:
  - net: "+5V"
    nominal_voltage_v: 5.0
    max_current_a: 1.0
    source_refs: [USB1]
    load_refs: [LDO1]
    decoupling_cap_refs: [C15, C23]
  - net: "3V3"
    nominal_voltage_v: 3.3
    max_current_a: 0.5
    source_refs: [LDO1]
    load_refs: [U1]
    decoupling_cap_refs: [C16, C18, C19, C20, C21, C22, C24]
devices:
  - refdes: "LDO1"
    dissipation_w: 0.85
    theta_ja_c_per_w: 65.0
    confirmed: true
```

## 注意事项与常见问题

> [!WARNING]
> 严禁凭空编造芯片电流或功耗；未核实的推断条目请保持 `confirmed: false`，以便团队评审时区分实测值与估算值。

- **Q：为什么同一块板在 CLI 和扩展里算出的压降不一样？**  
  A：请检查 CLI 是否通过 `--intent power-intent.yaml` 指定了与扩展相同的意图文件，且 `--dx-mm` 与 `--coupled` 选项一致。

---

## 相关教程

- [直流压降、过孔载流与电热耦合](../physics/dc-thermal.md)
- [电源完整性（PI）分析指南](../power-integrity/overview.md)

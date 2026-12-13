# 硬件版本控制、二进制锁与质量趋势

> 基于内容寻址对象库管理 PCB 快照、分支与受保护发布标签，用排他锁防止多人/Agent 静默覆盖，并持续追踪 QoR 质量趋势。

## 功能简介

PCB 工程包含二进制归档与复杂拓扑，传统文本 Git 难以直接防冲突。EprjPhys 内置两套协同工作区：

- **版本与锁（`Alt+4`）**：在工程目录维护 `.eprjphys/` 内容寻址硬件仓库（本地 Vault 支持每会话密钥加密），提供 SHA-256 规范化快照提交、分支、受保护发布标签（可强制要求 CI 签核通过）、逐字节检出恢复，以及带 TTL 与 Base SHA-256 漂移检测的 **排他二进制文件锁**；
- **质量趋势（`Alt+5`）**：读取追加式 `ledger.jsonl` 指标台账，以趋势曲线追踪历次提交与签核中的最大压降、温升、违例数等关键质量指标（QoR）。

![版本与锁工作区：二进制锁状态、快照提交与时间线](../assets/vcs-and-ci/versions-and-locks.png)

> 图中依次标出：`①` 顶栏实时二进制锁状态、`②` 刷新/发布标签/工程设置操作、`③` 提交当前板卡不可变快照、`④` 分支、发布标签与提交泳道图（可在右侧指定对比基线 A / 目标 B 或跳转趋势视图）。

## 功能入口

| 功能 | 扩展 UI 入口 | CLI 命令 | MCP 工具 |
| --- | --- | --- | --- |
| **初始化硬件版本库** | `版本（Alt+4）→ 初始化仓库` | `eprjphys chronicle genesis` | — |
| **查看状态与时间线** | `版本（Alt+4）` | `eprjphys chronicle overview` · `timeline` | `eprjphys_chronicle_overview` · `timeline` |
| **提交不可变快照** | `版本（Alt+4）→ 提交快照` | `eprjphys chronicle snapshot <板文件> -m "说明" [--require-lock]` | `eprjphys_chronicle_snapshot` |
| **分支与受保护发布标签** | `版本（Alt+4）→ + 新建 / 打发布标签` | `eprjphys chronicle lineage` · `milestone [--require-checks]` | — |
| **逐字节检出恢复** | `版本（Alt+4）→ 提交详情` | `eprjphys chronicle retrieve <ref> --out <目标文件>` | — |
| **二进制排他锁** | `版本（Alt+4）→ 加锁 / 释放锁` | `eprjphys chronicle claim` · `vacate` · `holders` | `eprjphys_chronicle_claim` · `vacate` · `holders` |
| **QoR 质量趋势曲线** | `趋势（Alt+5）` | `eprjphys chronicle journal` | — |

## 操作步骤

### 第一步：初始化仓库并申请二进制锁

1. 在顶栏连接工程目录后，按 **`Alt+4`** 进入 **「版本」** 工作区（首次使用点击初始化）。
2. 开始修改 PCB 前，先申请排他锁（或在终端执行 `eprjphys chronicle claim board.epro2 --owner engineer --reason "优化 3V3 回流" --ttl 3600`）。
3. 锁定成功后，顶栏右侧会高亮显示 **「engineer 持有 · 剩余 XX 分」**，防止其他协作者或 AI Agent 同时覆盖。

### 第二步：提交快照、打标签与查看质量趋势

1. 完成一阶段布线或缝合后，点击右上角 **「提交快照」** 填写提交说明，记录当前板卡 SHA-256 不可变快照。
2. 在时间线中选中任意历史提交，可在右侧面板直接选择对比版本点击 **「与所选对比」**（跳转 `Alt+2` 审查），或点击 **「在趋势中查看」**（跳转 `Alt+5` 趋势）。
3. 签核通过后，点击 **「打发布标签」** 创建不可变发布里程碑（如 `v1.0.0`），并释放文件锁。

## 命令行快速示例

```powershell
uv run eprjphys chronicle genesis
uv run eprjphys chronicle claim board.epro2 --owner alice --reason "route buck stage" --ttl 3600
uv run eprjphys chronicle snapshot board.epro2 -m "rev1: tighten 3V3 PDN pour" --owner alice --require-lock
uv run eprjphys chronicle timeline --limit 10
uv run eprjphys chronicle milestone v1.0.0 --require-checks
uv run eprjphys chronicle retrieve HEAD~1 --out restored_board.epro2
uv run eprjphys chronicle journal
```

---

## 相关教程

- [设计审查：2D 可视化 PCB Diff 与 ECN 物理归因](visual-diff.md)
- [多阶段硬件签核门禁（S0–S5）与 CI 流水线](signoff-gate.md)

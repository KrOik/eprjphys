# 多阶段硬件签核门禁（S0–S5）与 CI 流水线

> 通过声明式约束 `eprjphys.yaml` 执行 S0–S5 六阶段只读签核，输出 Markdown / JSON / SARIF / JUnit 报告并接入 GitHub / Gitea / Woodpecker CI。

## 功能简介

**签核门禁工作区（`Alt+3`）** 将投板前（Tape-out）与合并前（PR）的各类核查统一收口为确定性的六阶段流水线：

| 阶段 | 名称 | 检查内容 |
| --- | --- | --- |
| **S0** | 完整性校验 | 源板 SHA-256、文件结构与叠层解析完整性 |
| **S1** | BOM 与网表 | 必填 BOM 字段（型号/值/封装）与网表一致性 |
| **S2** | 语义 Diff | 相对基线的高危 ECN 变更拦截 |
| **S3** | 物理签核 | 直流压降、温升、过孔载流、回流跨分割、阻抗与容差预算 |
| **S4** | 约束即代码 | `eprjphys.yaml` 中声明的自定义规则与门禁阈值 |
| **S5** | 原生 DRC（可选） | 调用本机 `lceda-pro` 原生 DRC 复核 |

![签核门禁工作区：S0–S5 阶段卡片、KPI 与阻断项定位](../assets/vcs-and-ci/signoff-gate.png)

> 图中依次标出：`①` 一键执行 S0–S5 多阶段只读签核 / 定位首个阻断项、`②` 重新签核与导出 Markdown/JSON 报告、`③` 逐阶段状态卡片、关键 KPI 与阻断违例清单（支持一键跳转审查空间定位）。

## 功能入口

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面** | `左侧导航栏 → 签核` | 快捷键：`Alt+3` |
| **CLI（初始化模板）** | `eprjphys gate bootstrap [--board <板文件>]` | 生成 `eprjphys.yaml` 与 CI 工作流文件 |
| **CLI（执行签核）** | `eprjphys gate verdict [板文件] --manifest eprjphys.yaml --target pr-fast` | 支持 `pr-fast` / `tapeout-signoff` 等目标 |
| **MCP 工具** | `eprjphys_gate_verdict` | 供 AI Agent 自动运行并解读阻断项 |

## 操作步骤

### 第一步：生成 `eprjphys.yaml` 与 CI 模板

在工程根目录执行（或在扩展签核工作区按提示引导生成）：

```powershell
uv run eprjphys gate bootstrap --board board.epro2
```

该命令会在工程根目录生成声明式门禁配置 `eprjphys.yaml` 以及标准 CI 流水线模板（参考 [`docs/ci-templates/`](../../ci-templates/)，支持 GitHub Actions、Gitea Actions 与 Woodpecker CI）。

### 第二步：在扩展或 CI 中运行签核

1. 按 **`Alt+3`** 进入 **「签核」** 工作区，点击右上角 **「运行签核」**。
2. 流水线逐阶段执行完毕后，查看顶部结论条与 **S0–S5** 阶段卡片；点击任一阶段卡片可按阶段筛选下方违例清单。
3. 点击右上角 **「定位首个阻断项」** 或条目内的 **「在审查空间定位」**，快速核对具体器件位号与坐标。
4. 点击 **「更多 ▾」** 导出本次签核的 **Markdown / JSON** 报告归档；CLI 下还可附加 `--out-sarif` / `--out-junit` 对接代码托管平台的代码扫描面板。

## 注意事项与常见问题

> [!TIP]
> 建议在日常 PR 中运行 `--target pr-fast`（秒级完成完整性、BOM 与约束检查），在投板发布前运行全量 `tapeout-signoff` 并在通过后通过 `eprjphys chronicle milestone --require-checks` 打上受保护发布标签。

---

## 相关教程

- [硬件版本控制、二进制锁与质量趋势](versions-and-trends.md)
- [设计审查：2D 可视化 PCB Diff 与 ECN 物理归因](visual-diff.md)

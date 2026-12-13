# CLI、MCP 协议、DAG 宏编排与 HTTP 接口

> 面向脚本批处理、CI/CD 集成与 AI Agent 自动化闭环协作的命令行、MCP 与本地 HTTP 接口指南。

## 功能简介

EprjPhys 的全部核心能力均采用统一命名规范（单一真源 [`src/eprjphys/naming.py`](../../../src/eprjphys/naming.py)），在 CLI、MCP 与 HTTP 端保持一致的语义与结构化 JSON 输出：

- **CLI**：`eprjphys <域> <动作>`（默认输出紧凑单行 JSON，加 `--pretty` 格式化缩进）；
- **MCP**：`eprjphys_<域>_<动作>`（把 CLI 的空格换成下划线即一一对应）；
- **全量 14 个域、66 个命令与 50+ HTTP 路由矩阵**：请参阅 [`docs/feature-catalog.md`](../../feature-catalog.md)。

## 1. MCP 服务接入（AI Agent 闭环）

支持两种启动方式：

- **独立进程内 stdio 模式**（最简配置）：
  ```json
  {
    "mcpServers": {
      "eprjphys": {
        "command": "eprjphys",
        "args": ["engine", "standalone"]
      }
    }
  }
  ```
- **共享守护进程非阻塞代理模式**（与嘉立创扩展共用同一缓存与板卡句柄）：
  ```powershell
  uv run eprjphys engine tunnel --host 127.0.0.1 --port 49620
  ```

### 上下文优化原语（`xref`）

- **短句柄复用（`eprjphys_xref_decode`）**：`eprjphys_board_sanity` / `power_solve` / `remedy_propose` 会签发短句柄 `board_ref`（`c_*`）与 `patch_ref`（`p_*`），后续工具直接传入句柄即可避免重复解析板卡，并自动检测几何指纹冲突；
- **超大结果切片（`eprjphys_xref_slice`）**：超大载荷自动落入进程内 `ResponseStore` 并返回 `result_ref`（`res_*`），支持按路径切片、分页与子串检索，不撑爆大模型上下文窗口；
- **受控原始通道（`unsafe`）**：`eprjphys_unsafe_kernel` 与 `eprjphys_unsafe_edaapi` 默认隐藏，仅在显式传 `--expose-raw` 且通过 `ApiInvokePolicy` 校验时开放。

## 2. 声明式 DAG 多步宏计划（`macro`）

适合把“校验 → 电源初筛 → 阻抗检查 → 补孔规划 → 签核”编排为可断点续跑的 JSON/YAML 计划：

```powershell
# 编译并按拓扑分波执行 DAG 计划，同时写入预写 JSONL 日志
uv run eprjphys macro launch plan.yaml --log run.jsonl

# 若中途中断，从 JSONL 日志安全续跑未完成步骤（绝不自动重放不确定写操作）
uv run eprjphys macro recover run.jsonl
```

对应 MCP 工具：`eprjphys_macro_launch`、`eprjphys_macro_recover`。

## 3. 本地 HTTP Bridge 接口

守护进程默认监听 `http://127.0.0.1:49620`，提供健康检查、物理分析、拓扑、缝合、VCS、CI、多页租约与回环 OTA 接口，例如：

- `GET /health` · `GET /api/v1/diagnostics` · `POST /control/stop`
- `POST /api/v1/inspect` · `POST /api/v1/analyze` · `POST /api/v1/what-if` · `POST /api/v1/impedance`
- `POST /api/v1/topology/extract` · `POST /api/v1/pinout/extract`
- `POST /api/v1/gnd-return/scan` · `POST /api/v1/stitch/coverage` · `POST /api/v1/stitch/plan`
- `POST /api/v1/vcs/*` · `POST /api/v1/ci/run` · `POST /mcp`

完整路由清单见 [`docs/feature-catalog.md`](../../feature-catalog.md)。

---

## 相关教程

- [全量功能名录（Feature Catalog）](../../feature-catalog.md)
- [隐私、隐式水印与排障 FAQ](../appendix/privacy-watermark-and-faq.md)

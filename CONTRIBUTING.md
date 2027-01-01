# 参与 EprjPhys

当一段走线的实测压降与计算结果有出入时，工程师会回到板上，重新核对测点、负载和电流路径。对 EprjPhys 而言，这段查证的过程值得和最终的数值一起记录。它能帮助我们判断模型在哪些条件下适用，也能提醒后来使用它的人留意那些容易忽略的假设。

这样的记录可以是一则尚无定论的观察、一份可复现的算例，也可以是对代码或文档的修订。即使暂时无法解释差异，已有的观察和排查经过也足以发起一次讨论。

## 分享问题或想法

可以在 [GitHub Issues](https://github.com/KrOik/eprjphys/issues) 发起讨论，也可以在嘉立创 EDA 扩展广场留言。若已有相似案例，建议在原讨论中补充观察，便于对照不同条件下的结果。

- **反馈问题**时，可以简述预期与实际表现的差异。软件版本和复现步骤有助于定位问题。
- **对计算结果有疑问**时，输入参数、单位和对照结果往往最有帮助。例如，同一段走线在两种工具里算出的压降不同，可以先分享线长、线宽、铜厚和电流。
- **提出功能建议**时，可以从具体的设计任务谈起，说明现有流程在哪一步遇到了困难。实现方案可以一起讨论。

分享截图、日志或算例前，请先移除凭据和敏感信息。没有授权公开板卡时，可以用简化的示意图或自建算例说明问题。

## 提交文档或代码

修正错别字、补充示例或修复小问题，都可以直接提交 Pull Request（PR）。如果计划调整求解方法、引入较大依赖或改变现有工作流程，建议先开一个 Issue 交流思路，减少重复工作。

1. 在 GitHub 上 Fork [项目仓库](https://github.com/KrOik/eprjphys)，将自己的副本克隆到本地。
2. 从最新的 `main` 创建一个分支，尽量让每个 PR 聚焦一个问题。
3. 完成修改后，选择适合这次改动的方式验证，提交并推送到自己的分支。
4. 向 `KrOik/eprjphys` 的 `main` 分支发起 PR。如果还在探索方案，也欢迎先开 Draft PR，标出想听取意见的部分。

### 按需准备开发环境

只改文档时，可以直接在 GitHub 上编辑并预览 Markdown。开发代码时，按涉及的模块选择下面的命令，在仓库根目录运行即可。

**Python 后端**使用 Python 3.11 或更高版本和 uv。主要代码在 `src/eprjphys/`，测试在 `tests/`。

```powershell
uv sync --locked --extra dev
```

涉及有限元求解时，可改用 `uv sync --locked --extra dev --extra fem` 安装相关依赖。

**嘉立创 EDA 扩展**使用 Node.js 22.12 或更高版本和 npm。修改面板时，请编辑 `jlc-extension/iframe/src/` 下的源文件，生成的 `iframe/index.html` 无需提交。

```powershell
npm ci --prefix jlc-extension
```

### 如何验证改动

可以按改动范围选择对应的测试分层（`pyproject.toml` 已启用 `--strict-markers`，默认 `uv run pytest` 会自动跳过 `browser` 与 `private_corpus` 用例）：

| 改动 / 分层 | 建议的验证命令 | 预期运行依赖 |
| --- | --- | --- |
| 文档或示例 | 预览排版、打开相关链接，或照着步骤试一次 | 无 |
| 问题修复 / 核心 Python（`unit`） | `uv run pytest -m unit`（或指定单文件，例如 `uv run pytest tests/test_naming_policy.py`） | 仅 Python + `uv sync --locked --extra dev`（自动排除 `numerical`、`integration`、`e2e`、`benchmark`、`node`、`browser` 与 `private_corpus` 用例） |
| 物理求解器数值精度与网格收敛（`numerical`） | `uv run pytest -m numerical` | 仅 Python + `uv sync --locked --extra dev --extra fem`（不包含在 `pytest -m unit` 中） |
| MCP / HTTP 桥接 / 守护进程（`integration`） | `uv run pytest -m integration` | 仅 Python + `dev` 依赖 |
| 端到端链路 / CLI / HTTP 桥接 / CI 流程（`e2e`） | `uv run pytest -m e2e` | 仅 Python + `dev` 依赖（不包含在 `pytest -m unit` 中） |
| 性能与大规模回归基准（`benchmark`） | `uv run pytest -m benchmark` | 仅 Python + `dev` 依赖（不包含在 `pytest -m unit` 中） |
| 扩展脚本与离线 JS 契约（`node`） | `uv run pytest -m node` 或 `npm run check --prefix jlc-extension` | Node.js 22.12+ |
| 扩展界面与真实浏览器交互（`browser`） | `uv run pytest -m browser --run-browser` | Playwright + Chromium / Chrome（按需显式开启） |
| 私有/本地板卡回归库（`private_corpus`） | `uv run pytest -m private_corpus --run-private-corpus` | 本地私有板卡导出或 `EPRJPHYS_PUBLIC_EVAL_DIR` / `EPRJPHYS_EVAL_MANIFEST` |
| 仓库布局与测试分层守卫 | `uv run python scripts/check_test_tiers.py` 与 `uv run python scripts/check_layout.py` | Git + Python |

默认运行 `uv run pytest` 会执行 `unit`、`analytical`、`numerical`、`integration`、`e2e`、`benchmark` 与 `node` 分层，并自动取消选择需要显式开启的 `browser` 与 `private_corpus` 用例；`pytest -m unit` 仅收集纯 Python 单元测试，不会包含 `numerical`、`e2e` 或 `benchmark` 标记用例。求解器或算法改动建议同时用同一组输入对比修改前后的数值，注明单位和预期差异。

如果受 EDA 版本、设备或测试环境所限，可以先提交已有的工作，在 PR 中说明已验证的范围和仍需协助的部分，便于评审时共同补充。

## 异步协作与评审

建议在 PR 中简述改动的原因、做法和验证结果，并附上相关 Issue 的链接。以下是一则简短的示例。

> 导出结果时，表头漏掉了电压单位。我补上了 mV，并用同一个算例对比了两次导出，数值没有变化。目前只在 Windows 上验证过，欢迎帮忙确认其他平台的显示效果。

参与者分处不同的时区，可以按各自的节奏回复。评审中若有分歧，可以选取同一个算例，比较各自的假设与结果。若在其他渠道商定了方案，也请在 Issue 或 PR 中简要记录结论和取舍的理由，方便日后回顾。

## 许可与第三方代码

EprjPhys 采用 [Apache-2.0](LICENSE) 许可。如果改动引用或改编了第三方代码，请注明来源和许可证，并保留原有的许可声明。可以参考[第三方声明](THIRD_PARTY_NOTICES.md)中的示例。

## 致谢

一块板调试完成后，仍愿意花时间整理测量条件、复现问题、写下曾经走过的弯路，是一份难得的慷慨。

感谢每一位分享工程经验、核验结果、修订文档和改进代码的贡献者。愿这些记录能让素未谋面的同行，在下一块板的设计阶段，就有机会问出我们当初在调试台前才想到的问题。

# 多物理场联合签核档案（Multi-Physics Signoff Dossier）

模块：`src/eprjphys/services/multiphysics_signoff.py`

## 设计原则

将跨物理域（压降、热、SI、PI、EM、热机）的求解结果汇总为单一可审计 JSON 档案与 Markdown 报告，并强制执行可信度分层门禁：

- **`verified` 且通过检查**：计入 `verified_checks`。
- **`verified` 且未通过检查 / 求解报错 / 无源性（`passivity_ok=False`）**：计入 `blocking_issues`，总状态置为 `blocked`。
- **`screen_only` 或 `unverified`**：计入 `screen_only_checks`，**绝不静默升级为 `signoff_ready`**；无阻断项时总状态保持为 `screening_only` 并在 `signoff_blockers` 中显式说明。
- **完整性封签**：默认调用 `build_payload` 与 `seal_structured_dict` 附加 `EPWM v1` 盲水印封签（`integrity_seal`）。

## 主要接口

- `build_multiphysics_signoff_dossier(board_name, studies, *, surface="cli", include_seal=True, seal_key=None)`：规范化多研究输入，执行分层门禁并可选附加封签。
- `render_signoff_markdown(dossier)`：导出包含状态总览、研究矩阵、阻断项、告警与签核门禁说明的 Markdown 报告。

## 回归测试

- `tests/test_multiphysics_signoff.py`：覆盖真实求解器输出汇总、封签验真、`screen_only` 禁止误放行、纯 `verified` 放行与无源性/超限阻断。

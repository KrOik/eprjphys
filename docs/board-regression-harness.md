# 公开实板与 STEP 夹具自动化回归服务

`eprjphys.services.board_regression_harness` 自动扫描 `tests/fixtures/public/` 下的全部公开 `.epro2`/`.eprj3`/`.step` 文件，批量运行实板联合评估报告与真实 B-Rep STEP 稳态/瞬态热接触管线，输出结构化结果与 Markdown 表格。

- **架构层级**：`services` 层编排 `board_full_signoff_report` 与 `step_contact`，无反向依赖
- **覆盖样本**：`mini_2layer.epro2`、`mini_4layer.eprj3`、`daplink_sanitized.epro2`、`daplink_sanitized_v2.epro2`、`thermal_feet.step`

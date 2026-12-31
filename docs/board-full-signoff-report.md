# 实板多物理场联合评估报告生成服务

`eprjphys.services.board_full_signoff_report` 基于 `adapters.load_board` 读取 `.epro2`/`.eprj3` 实板文件，串联叠层均匀化、阻抗调宽、PDN 腔体模态、过孔电热修复、电源树三维非线性热场、Kirchhoff 模态振动与 CLT 热翘曲评估，输出 R3 分级标识的 Markdown 与 JSON 报告。

- **架构层级**：`services` 层编排 `adapters` 与 `solvers`，无反向依赖
- **验证项**：在公开脱敏实板 `mini_2layer.epro2` 与 `mini_4layer.eprj3` 上全部守恒与解析核验通过
- **适用边界**：板级振动与翘曲为均质裸板初筛，正式签核需器件附加质量与实测约束

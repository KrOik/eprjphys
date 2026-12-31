# Foster RC 热网络 SPICE 子电路导出

模块：`eprjphys.solvers.sparam_spice_macromodel_export`

## 功能与验证

将多阶 Foster RC 网络序列化为标准 SPICE `.subckt` 文本并支持往返解析校验。

- 4 阶模型往返误差：`0.00e+00`（`< 1e-11`）。
- 耗时：`0.12 ms`，可信度：`verified`（解析往返）。

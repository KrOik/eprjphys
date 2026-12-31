# Touchstone `.s2p`/`.s4p` 导出与无源/互易/因果校验

模块：[`src/eprjphys/solvers/touchstone_validator.py`](../src/eprjphys/solvers/touchstone_validator.py)  
测试：[`tests/test_touchstone_validator.py`](../tests/test_touchstone_validator.py)

## 功能与验证指标

- 支持 2 端口 `.s2p` 与 4 端口 `.s4p` 的 Touchstone 1.1 `RI`/`MA`/`DB` 三种格式导入与导出，往返误差 `< 1e-9`。
- 逐频点执行 SVD 无源性（`max_sv <= 1 + 1e-9`）、转置互易性（`||S - S^T|| <= 1e-9`）与加窗 `irfft` 离散因果性评估。
- 提供 `export_and_validate_mtl_touchstone` 一键生成并复核耦合微带传输线 `.s2p`/`.s4p` 文件。

## 适用边界与可信等级

- 无源性与互易性判定标注 **`verified`**；带限 `irfft` 因果比在极端延迟混叠下仅供参考。

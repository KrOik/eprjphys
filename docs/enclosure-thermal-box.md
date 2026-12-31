# 机箱-PCB 非线性耦合稳态热网络

模块：[`src/eprjphys/solvers/enclosure_thermal_box.py`](../src/eprjphys/solvers/enclosure_thermal_box.py)  
测试：[`tests/test_enclosure_thermal_box.py`](../tests/test_enclosure_thermal_box.py)

## 物理模型与数值方法

- 建立 `[T_pcb, T_air_int, T_wall_out]` 三节点非线性热平衡方程组（内壁温度经箱壁导热热阻解析消元）。
- 涵盖双表面漫灰封闭腔体辐射换热、自然/强迫对流换热、铝/钢/ABS 塑料箱壁导热及可选风扇换气散热。
- 通过 `scipy.optimize.root` 求解至全局与节点能量守恒残差均 `< 1e-10`。

## 适用边界与可信等级

- 能量守恒已严格验证，但因集总等温节点忽略腔内分层与热点，总体标注为 **`screen_only`**。

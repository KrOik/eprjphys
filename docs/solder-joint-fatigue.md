# 焊点热循环剪切疲劳（Engelmaier + Norris–Landzberg）

模块：[`src/eprjphys/solvers/solder_joint_fatigue.py`](../src/eprjphys/solvers/solder_joint_fatigue.py)  
测试：[`tests/test_solder_joint_fatigue.py`](../tests/test_solder_joint_fatigue.py)

## 物理模型

- 根据封装对角线中性点距离 `DNP`、焊球高度、CTE 失配与温变幅值计算 Engelmaier 循环剪切应变幅 `Δγ`。
- 支持 `sac305` 与 `sn63pb37` 通用合金参数，输出试验中位寿命 `N50`、威布尔 1% 失效率寿命 `N1` 及 Norris–Landzberg 加速因子折算的现场工作年限。

## 适用边界与可信等级

- 经验寿命初筛模型，统一标注 **`screen_only`**；正式可靠性评估应结合局部有限元翘曲分析与温循实测标定。

# USB-C PD 接口分流、走线自热与线缆压降分析（`usb_pd_cable_thermal.py`）

## 物理模型
- 建立并联 VBUS 触点电导分流网络（支持单针接触劣化系数）、铜走线焦耳自热温变电阻不动点闭合及往返线缆功耗账本。
- **验证与局限**：KCL、功率守恒 `< 1e-12`，热闭合 `< 1e-11 K`（`circuit_confidence="verified"`）；触点温升对比 USB-IF 30 K 门限（`screen_only`）。

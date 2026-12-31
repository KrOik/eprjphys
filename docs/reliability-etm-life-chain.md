# 电-热-力（ETM）耦合 PCB 可靠性寿命链评估

`eprjphys.solvers.reliability_etm_life_chain` 串联 IEC 60028 焦耳自热、CLT 热翘曲、SAC305 Garofalo 蠕变疲劳与 Black 电迁移 MTTF，提供统一可靠性趋势初筛。

- **验证项**：零电流环境极限、电流升高导致结温升高与寿命单调下降
- **可信度**：`screen_only`（签核需热循环与电迁移试验标定）

# IEC 60751 PT100/PT1000 RTD 线制补偿与自热（`rtd_pt100_compensation.py`）

## 物理模型
- 精确实现 Callendar–Van Dusen 正反演（正温解析二次式、负温牛顿法，往返误差 `< 1e-10 K`），对比 2/3/4 线制引线误差并叠加激励焦耳自热与等级公差 RSS 预算。
- **置信等级**：`cvd_confidence="verified"`，整通道误差预算为 `screen_only`。

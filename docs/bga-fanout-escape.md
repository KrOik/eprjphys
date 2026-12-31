# BGA 扇出逃逸通道与层数估算（`bga_fanout_escape.py`）

根据 BGA 阵列行列数、球间距、焊盘直径、线宽/线距规则与电源地引脚占比，计算单通道可穿线数（`tracks_per_channel`）、狗骨（Dog-bone）通孔物理可行性及 HDI 盘中孔（Microvia-in-Pad）对比，给出所需最少信号层数与推荐总叠层数。

## 核心接口

- `evaluate_bga_escape(spec)`：返回逐圈球数分布、标准狗骨扇出与 HDI 盘中孔的通道容量、最少信号层数、推荐偶对称 PCB 总层数及节省层数 `hdi_layer_savings`（`screen_only`）。

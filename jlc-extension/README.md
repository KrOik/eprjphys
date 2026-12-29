# EprjPhys

EprjPhys 是一款为嘉立创 EDA 专业版开发的开源 PCB 分析插件。打开拓扑图，就能看清电源从哪来、信号接到哪。投板前，还能查压降和温升，检查信号质量，对比两版 PCB 的改动。

[使用教程](https://eprjphys.netlify.app/getting-started/overview.html) · [精度验证](https://eprjphys.netlify.app/getting-started/accuracy-and-benchmarks.html) · [仓库主页](https://github.com/KrOik/eprjphys)

**作者的话**　[产品定位](https://eprjphys.netlify.app/notes/product-positioning.html) · [赛道选择](https://eprjphys.netlify.app/notes/direction.html) · [关于模型](https://eprjphys.netlify.app/notes/models.html)

## 看懂整板连接

### 1. 整板拓扑、电源树与通路寻路

打开 **拓扑 → 全板总览**，从主控 U1 开始，沿不同颜色的连线找到 USB 接口、晶振和供电器件；可一键切换到 **电源树**（追踪 USB1 → LDO1 → 3V3 各分支）、**数据流级联**、**时钟与晶振**，或在 **通路寻路** 中任选两颗器件展开网络名和两端引脚对（如 USB1 到 U1 的 `D+/PA12`、`D−/PA11`）。

![整板拓扑以 U1 为中心，蓝色连线通向 USB1 和排针，青色连线标出时钟，金色连线标出供电关系](images/preview-board-topology.png)

## 电热与信号分析

### 2. 哪段走线压降大？哪里最热？

EprjPhys 在 PCB 上显示压降、电流密度和温度，双击热点即可定位。

![示例板 3V3 底层的同一片区域，右上方 C20 附近压降较大，下方 C18 附近温度较高](images/preview-thermal.png)

### 3. 加一颗地孔，回流怎么变？

右图红圈是虚拟地孔，对照两图箭头即可直观评估高频回流改善效果。

![同一频率、相位和色标下的改前与改后对照。300 MHz 时，虚拟地孔的本层入孔电流从 0 增至 105.32 mA](images/preview-gnd-return.png)

### 4. 负载突变，电压跌多少？（PI）

模拟负载阶跃，读出电压跌落和过冲，核对去耦电容的有效容值与回路电感。

![3V3 上的 U1 加载 150 mA 时电压下探，卸载时上冲。阶跃跌落和释放过冲均为 25.83 mV](images/preview-pi.png)

### 5. USB 差分阻抗达标吗？（SI）

目标 90 Ω，估算 139.2 Ω。用反射曲线查阻抗突变，再结合统计眼图评估裕量。

![示例板 USB 差分阻抗估算值比目标高 54.7%，统计眼图的眼高为 778.2 mV，眼宽为 0.927 UI](images/preview-si.png)

## 改版审查与投板预检

### 6. 两版 PCB 改了哪段线？

支持覆盖、卷帘与闪烁对比两版 PCB 改动，点选走线查线宽变化，同时对比 BOM、网表与物理指标归因。

![审查视图高亮示例板的两段 3V3 走线，检查器显示选中线段从 0.254 mm 加宽到 0.406 mm](images/preview-diff.png)

### 7. 投板前，还有哪些问题没解决？

在 **签核** 里汇总 S0–S5 各阶段检查结果。点选标红的阻断项，右侧即列出规则说明、根因与涉及的网络。

![签核结果、H3 和 H4 的阻断项，以及 H3 引脚网络不一致的根因说明](images/preview-signoff.png)

## 辅助设计

### 8. 合规丝印、滤波计算与 ESD 选型

支持将自定义 Logo 矢量化转丝印并拖动、缩放、旋转放置（另含 37 项内置合规标识与组合条）；内置 **滤波与 ESD 工作台** 可按截止频率自动匹配 E24 标准阻容值，并自动识别 USB 等端口推荐低容 TVS 防护方案。

![左侧是导入的 EprjPhys 原图，右侧是底层丝印预览，可拖动蓝色边框的手柄调整大小和角度](images/preview-silkscreen.png)

*以上均为插件实拍，仿真结果仅供预检和参考，不能替代专业仿真与实测。*

---

## 怎么用

### 第 1 步　启用扩展，打开面板

1. 在嘉立创 EDA 专业版 4.1 及以上版本中，打开 **高级 → 扩展管理器**，安装或点击 **导入** 载入 `eprjphys.eext` 并启用。
2. 进入扩展 **配置**，勾选 **允许外部交互**（用于连接本机引擎）和 **显示在顶部菜单**。
3. 点击顶部菜单 **EprjPhys → 打开面板**。

### 第 2 步　一键下载并启动本机引擎

面板左下角显示 **就绪** 时，直接跳到第 3 步。未连接时，点击左下角的引擎状态，展开 **部署与修复**：

1. 点击面板中的 **下载内置引擎包 (.whl)**，直接从扩展包内将同版本后端引擎轮子保存到本地文件夹（无需访问 GitHub）。
2. 如果本机尚未安装 `uv`，点 **复制安装 uv**，在 PowerShell 执行后重开终端。
3. 在保存 `.whl` 的文件夹打开 PowerShell，依次点击 **复制引擎安装命令** 与 **复制启动命令** 并执行（默认监听 `http://127.0.0.1:49620`）。
4. 回到面板点 **重新连接**，确认左下角显示 **就绪**。

### 可选　让 AI 助手完成接入

点击底栏引擎状态，展开 **接入 AI 助手 · Skill 与 MCP**，点击 **下载内置 Skill 与 MCP 包 (.zip)** 与 **复制给 AI 的安装说明**，把文字及导出的内置引擎 `.whl`、Skill 与 MCP 压缩包交给能操作本机的 AI 助手，即可按 `AGENT-SETUP.md` 自动完成后端、完整 Skill 与 MCP 配置。

### 第 3 步　跑一次检查

- **没有现成的 PCB？** 点面板中的 **打开示例板**，插件会自动完成首次电热预检。
- **检查自己的板**：在嘉立创 EDA 打开 PCB，选好电源网络、核对电压和负载电流，点击右上角 **同步并检查**；双击任意热点即可在 PCB 画布中定位高亮。

---

## 详细使用教程与反馈

[安装图解](https://eprjphys.netlify.app/getting-started/install-and-menu) · [首次检查](https://eprjphys.netlify.app/getting-started/quickstart) · [教程总览](https://eprjphys.netlify.app/guide/) · [项目主页](https://github.com/KrOik/eprjphys) · [问题反馈](https://jlc-ext.com/item/gmikel/eprjphys)

## 商标与非关联声明

本扩展为独立开源项目，与 **嘉立创 EDA（JLCEDA）**、**EasyEDA** 或其所属公司不存在官方隶属、背书或授权代理关系。文中及文档提及的 **嘉立创 EDA**、**立创 EDA**、**JLCEDA**、**EasyEDA**、**立创·DAPLINK** 以及验证章节引用的开源工具名称（**scikit-fem**、**Elmer FEM**、**OpenEMS**、**Ngspice**）均归各自权利人或开源社区所有；详见仓库 `THIRD_PARTY_NOTICES.md` 与 [网站与教程授权说明](https://eprjphys.netlify.app/disclaimer.html)。

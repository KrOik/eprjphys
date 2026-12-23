# EprjPhys

EprjPhys 是一款为嘉立创 EDA 专业版开发的开源 PCB 分析插件。打开拓扑图，就能看清电源从哪来、信号接到哪。投板前，还能查压降和温升，检查信号质量，对比两版 PCB 的改动。

[使用教程](https://eprjphys.netlify.app/getting-started/overview.html) · [精度验证](https://eprjphys.netlify.app/getting-started/accuracy-and-ansys-benchmark.html) · [仓库主页](https://github.com/KrOik/eprjphys)

**作者的话**　[产品定位](https://eprjphys.netlify.app/notes/product-positioning.html) · [赛道选择](https://eprjphys.netlify.app/notes/direction.html) · [关于模型](https://eprjphys.netlify.app/notes/models.html)

## 看懂整板连接

### 1. 拿到一块陌生的板，先看哪里？

打开 **拓扑 → 全板总览**，从主控 U1 开始，沿不同颜色的连线找到 USB 接口、晶振和供电器件。只想看一类连接时，可以切换到电源树、数据流级联或时钟与晶振。

![整板拓扑以 U1 为中心，蓝色连线通向 USB1 和排针，青色连线标出时钟，金色连线标出供电关系](images/preview-board-topology.png)

### 2. USB 供电后，哪些器件用上了 3V3？

切到 **电源树**，从左侧 USB1 沿 +5V 找到稳压器 LDO1，再沿 3V3 分支查看主控和排针。下图放大了 USB1、LDO1 和 U1 之间的供电关系。

![电源树显示 USB1、LDO1、U1 和各排针之间的供电路径，下半部分放大供电主干](images/preview-power-tree.png)

### 3. USB 的 D+ 和 D− 接到哪只脚？

在 **拓扑 → 通路寻路** 里选 USB1 和 U1 查通路。双击连线，展开网络名和两端引脚。

![USB1 到主控 U1 的连接图和引脚对。D+ 接 PA12，D− 接 PA11](images/preview-topology.png)

## 电热与信号分析

### 4. 哪段走线压降大？哪里最热？

EprjPhys 在 PCB 上显示压降、电流密度和温度。双击热点即可定位。

![示例板 3V3 底层的同一片区域，依次显示压降、电流密度和温度。右上方 C20 附近压降较大，下方 C18 附近温度较高](images/preview-thermal.png)

### 5. 加一颗地孔，回流怎么变？

右图红圈是虚拟地孔。对照两图的箭头看回流变化。

![同一频率、相位和色标下的改前与改后对照。300 MHz 时，虚拟地孔的本层入孔电流从 0 增至 105.32 mA](images/preview-gnd-return.png)

### 6. 负载突变，电压跌多少？（PI）

模拟负载阶跃，读出电压跌落和过冲，核对去耦电容的有效容值。

![3V3 上的 U1 加载 150 mA 时电压下探，卸载时上冲。阶跃跌落和释放过冲均为 25.83 mV](images/preview-pi.png)

### 7. USB 差分阻抗达标吗？（SI）

目标 90 Ω，估算 139.2 Ω。用反射曲线查阻抗突变，再看统计眼图。

![示例板 USB 差分阻抗估算值比目标高 54.7%，统计眼图的眼高为 778.2 mV，眼宽为 0.927 UI](images/preview-si.png)

## 改版审查与投板签核

### 8. 两版 PCB 改了哪段线？

拖动卷帘看改动，点选走线查线宽。还能对比 BOM 和网表。

![审查视图高亮示例板的两段 3V3 走线，检查器显示选中线段从 0.254 mm 加宽到 0.406 mm](images/preview-diff.png)

### 9. 投板前，还有哪些问题没解决？

在 **签核** 里查看各阶段的检查结果。先选一条标红的阻断项，再看右侧的规则说明和涉及的网络。图中 H3 的引脚在原理图与 PCB 上归属不同网络，需要核对接线。

![从上到下依次为签核结果、H3 和 H4 的阻断项、H3 引脚网络不一致的原因](images/preview-signoff.png)

## 辅助设计

### 10. Logo 做成丝印，放哪儿合适？

图片转丝印后可拖动、缩放和旋转。另有 37 个内置标识可组合。

![左侧是导入的 EprjPhys 原图，右侧是底层丝印预览，可拖动蓝色边框的手柄调整大小和角度](images/preview-silkscreen.png)

### 11. 算 RC 滤波参数，选 ESD 器件

按截止频率匹配标准阻容值。识别 USB 等接口，推荐 ESD 器件。

![一阶 RC 低通目标为 10 kHz，选用 1.6 kΩ 和 10 nF 后约为 9.95 kHz。下方是 USB 2.0 的两路低容 ESD 阵列建议](images/preview-filter-esd.png)

*以上均为插件实拍，部分画面已局部放大或拼接。仿真结果仅供预检和参考，不能替代专业仿真与实测。*

---

## 怎么用

### 第 1 步　启用扩展，打开面板

在嘉立创 EDA 专业版 4.1 及以上版本中，打开 **高级 → 扩展管理器**，安装并启用 **EprjPhys**。已有 `.eext` 包可点 **导入**。

进入 **配置**，勾选 **允许外部交互** 和 **显示在顶部菜单**。前者用于连接本机引擎。

点击 **EprjPhys → 打开电热与回流预检面板**。窗口较窄时，可在 **帮助** 右侧的下拉菜单里找 **EprjPhys**。

![依次打开高级菜单里的扩展管理器，在配置页勾选两项，再从 EprjPhys 菜单打开电热与回流预检面板](images/preview-setup.png)

### 第 2 步　连接本机引擎

左下角显示 **就绪** 时，直接跳到第 3 步。未连接时，点击左下角的引擎状态，展开 **部署与修复**。

在 Windows x64 上，用 PowerShell 逐条执行从面板复制的命令。测试构建请先进入配套的 `.whl` 所在文件夹，核对插件和后端的版本一致。

1. 如果还没装 `uv`，点 **复制安装 uv**，执行后重开 PowerShell。
2. 点 **复制引擎安装命令** 并执行。安装完成后，点 **复制启动命令** 并执行（默认命令为 `eprjphys daemon start --host 127.0.0.1 --port 49620`，默认监听 `http://127.0.0.1:49620`；可用 `eprjphys daemon status` 或 `eprjphys kit doctor` 查看状态）。
3. 回到面板，点 **重新连接**，确认左下角显示 **就绪**。如需在设置中自定义地址，推荐使用带 `http://` 的完整形式（如 `http://127.0.0.1:49620`）。

![部署与修复中的复制命令按钮、重新连接按钮，以及连接成功后的绿色就绪状态](images/preview-engine.png)

下载提示 404 时，请到[版本下载页](https://github.com/KrOik/eprjphys/releases)查找同一版本的插件和引擎。

### 可选　让 AI 助手完成接入

接入后，可以试着问助手「从 USB1 到 U1 经过哪些网络？请列出每一跳的器件和引脚对。」

点击底栏引擎状态，打开 **接入 AI 助手 · Skill 与 MCP**。点 **复制给 AI 的安装说明**，把文字和同版本安装包交给能操作本机的助手。它会按 `AGENT-SETUP.md` 检查后端、完整 Skill、MCP 和扩展。安装引擎后，也可运行 `eprjphys kit info --agent-setup` 查看步骤。

手动配置时，按客户端选择 JSON（`eprjphys kit info --mcp-config stdio`）或 Codex TOML（`eprjphys kit info --codex-config stdio`）的 **复制生成命令**，在终端执行，再合并输出中的 `eprjphys` 项；仅支持 Streamable HTTP 的客户端可将 `stdio` 改为 `http`（端点 `http://127.0.0.1:49620/mcp`，或运行 `eprjphys mcp serve-http --host 127.0.0.1 --port 49620`）。默认只列基础工具，使用 `eprjphys_kit_tools` 按需展开。设置中的“检测服务”会原地显示结果，后台重试不会自动打开引擎抽屉。

### 第 3 步　跑一次检查

**没有现成的 PCB？** 点 **打开示例板**，插件会自动检查。图中是示例板 +5V 网络在 1 A 负载下的结果。

**检查自己的板**　在嘉立创 EDA 打开 PCB，等面板读出网络。选好电源网络，核对电压和负载电流，点右上角的 **同步并检查**。双击热点可在 PCB 中定位并高亮。

![上方为两个检查入口。内置示例板选中 +5V 网络，负载电流为 1 A，检查完成后显示最大压降 9.3 mV](images/preview-quickstart.png)

**复现第 4 节的电热图**　在示例板选 **3V3**，电流填 **0.5 A**。展开 **高级**，选 **精细（0.25 mm）**，勾选 **同时评估温升**。点 **同步并检查**，切到 **底层**，放大 C18 至 C21 所在区域，切换压降、电流密度和温度。

---

## 详细使用教程与反馈

[安装图解](https://eprjphys.netlify.app/getting-started/install-and-menu) · [首次检查](https://eprjphys.netlify.app/getting-started/quickstart) · [教程总览](https://eprjphys.netlify.app/guide/)

[项目主页](https://github.com/KrOik/eprjphys) · [版本下载](https://github.com/KrOik/eprjphys/releases)

哪一步卡住了？还想检查什么？欢迎[反馈问题或建议](https://github.com/KrOik/eprjphys/issues)。

反馈故障时，请附上插件和引擎版本、操作步骤、预期与实际结果。截图注意自行保护项目敏感信息。

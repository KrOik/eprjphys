<div align="center">

<img src="docs/assets/readme/logo.png" width="80" alt="EprjPhys">

# EprjPhys

### 打样之前，发现板上的物理隐患。

`#嘉立创EDA AI生态热身赛`

面向嘉立创 EDA 专业版，提供 PCB 物理预检引擎与改版对比服务。<br>
在投板前检查供电热点、地回流与地弹噪声、高速信号完整性，直观对比每一次改版差异；<br>
提供专业服务器部署、企业私有化部署与个人本地部署全套方案。

**[立即下载](https://github.com/KrOik/eprjphys/releases)** | **[使用教程](https://eprjphys.netlify.app/guide/)** | **[精度验证](https://eprjphys.netlify.app/getting-started/accuracy-and-benchmarks.html)** | **[我们的碎碎念](https://eprjphys.netlify.app/guide/#三十五、我们的碎碎念)**

</div>

---

## 检查板上热点

通过物理求解引擎计算供电网络的压降、电流密度与局部温升。从全板热力分布直接定位到压降偏大的细窄铜颈、高负载过孔与发热集中区域；双击热点即可回到 PCB 对应位置高亮查看，并结合各支路安全承载上限核对供电裕量。

<table>
<tr>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/hotspots-1-board.png" alt="板级等温线与发热峰值示意"><br>
<b>全板温升与压降分布</b><br>
<sub>直观呈现供电通路上的电压跌落梯度与芯片周边温升集中区。</sub>
</td>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/hotspots-2-screen.png" alt="热点摘要与支路安全承载上限"><br>
<b>热点读数与支路承载力</b><br>
<sub>清晰汇总最大压降、峰值电流密度、最高温度及受限支路的瓶颈坐标。</sub>
</td>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/hotspots-3-detail.png" alt="底层走线压降与热点局部放大"><br>
<b>局部瓶颈走线定位</b><br>
<sub>在同一片区域切换压降、电流密度与温度，看清具体器件焊盘与铜颈压降。</sub>
</td>
</tr>
</table>

---

## 检查地回流与地弹噪声

沿铜层追踪高频与开关电流的真实回流路径，找出跨分割绕行和容易受干扰的时钟、接口等敏感引脚，直接读出峰值地弹噪声。修改版图前可先在画面上放置虚拟地孔或调整去耦容值，并排对比加孔前后的电流分流与噪声下降幅度。

<table>
<tr>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/return-1-board.png" alt="双层电路板地回流回路示意"><br>
<b>跨层地回流追踪</b><br>
<sub>识别高速线与开关电源在参考地平面上的回流闭合路径与谐振频点。</sub>
</td>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/return-2-screen.png" alt="铜层回流场与敏感端峰值地弹读数"><br>
<b>回流场图与峰值地弹</b><br>
<sub>扫描谐振频点下的铜层电流密度分布，直接标出最差敏感引脚的峰值地弹电压。</sub>
</td>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/return-3-detail.png" alt="虚拟加孔前后的回流箭头对比"><br>
<b>虚拟加孔前后对照</b><br>
<sub>不改动原板即可预演补孔效果，在同一色标下对比回流方向与入孔分流电流。</sub>
</td>
</tr>
</table>

---

## 检查信号完整性

对照目标阻抗筛查单端走线与高速差分对的阻抗偏差、对内等长偏斜及制板公差影响，自动给出线宽与线距调整建议。结合时域反射曲线排查路径上的阻抗突变点，并通过统计眼图与突发负载跌落波形评估高速接口传输质量。

<table>
<tr>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/signal-1-board.png" alt="高速信号统计眼图示意"><br>
<b>高速信道质量预检</b><br>
<sub>在布线阶段快速评估高速接口的阻抗匹配程度与信号张开裕量。</sub>
</td>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/signal-2-screen.png" alt="单端与差分走线阻抗筛查及调宽建议重点放大"><br>
<b>单端与差分阻抗筛查</b><br>
<sub>聚焦呈现每组高速网络的仿真估算阻抗、超标比例、对内偏斜与线宽调整建议。</sub>
</td>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/signal-3-detail.png" alt="差分阻抗超标判定与统计眼图读数"><br>
<b>偏差判定与统计眼图</b><br>
<sub>直接读取差分阻抗偏差百分比，核对均衡后的统计眼高与眼宽指标。</sub>
</td>
</tr>
</table>

---

## 版本对版本对比

提供面向硬件迭代的版本对比服务，支持通过叠加、卷帘与闪烁视图直观比对两版 PCB 的走线、铺铜、器件位置及物料网表差异。系统自动将版图上的几何改动与压降、回流跨分割及阻抗等物理指标变化关联起来，一眼确认改板是否真正改善了电气表现。

<table>
<tr>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/diff-1-board.png" alt="两版电路板走线差异对照示意"><br>
<b>跨版本版图差异对照</b><br>
<sub>清晰标示基线版本与当前版本之间的新增、移除与修改走线和铺铜。</sub>
</td>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/diff-2-screen.png" alt="卷帘对比视口与右侧物理指标归因重点放大"><br>
<b>卷帘对比与物理归因</b><br>
<sub>对照版图几何改动，同步查看该处修改带来的最大压降与违例数量变化。</sub>
</td>
<td width="33.3%" valign="top">
<img src="docs/assets/readme/diff-3-detail.png" alt="单段走线改前与改后线宽对比"><br>
<b>局部变更前后读数</b><br>
<sub>点选单处变更线段即可并排核对基线版本与当前版本的实际线宽和层别。</sub>
</td>
</tr>
</table>

扩展工作台同时内置板级拓扑引脚寻路、自定义图案转丝印、常用滤波器参数计算与外部接口防护选型等实用工具；完整的安装与面板操作指南请访问上方的使用教程。

---

## 部署方案与工程集成

同一套引擎可在本机、企业内网或计算服务器运行，自动分配多核算力，为布线操作预留资源。推荐开启性能模式，按设定精度全量求解。

- 多人共享算力时会话相互隔离，受管板文件与历史版本加密保存，工程无需第三方中转。详见[部署指南](docs/enterprise-architecture.md)。
- **AI Agent 与自动化协同**：通过配套的 MCP Bridge 与 Skills 套件，让主流 AI Agent 框架基于真实物理计算数据完成读板、试算与改板核验，接入说明请参阅 [Agent 与 MCP 接入指南](skills/eprjphys/AGENT-SETUP.md)；全量接口索引见 [功能名录](docs/feature-catalog.md)。

---

## 交流与开源合作

一块板从设计、打样到实测，往往要经过许多次取舍。最终的布线留在了工程文件里，工程师当时为什么这样走线、又是哪一次测量让团队重新审视原先的判断，却很少有机会一同留下来。 <!-- eds-allow: copy -->

我们欢迎硬件工程师、研发团队与嘉立创 EDA 生态伙伴，结合真实板卡案例，分享这些取舍及其背后的依据。我们希望借此改进 EprjPhys 的物理预检与 AI 辅助设计，让工程师在下一次面对相似的选择时，能看清建议所依据的条件，也知道哪些地方仍需亲自验证。

如有问题反馈、功能建议或合作想法，欢迎提交 [GitHub Issues](https://github.com/KrOik/eprjphys/issues)，也欢迎直接在 **嘉立创 EDA 扩展广场评论区留言**。参与文档、算法或代码协作，请参阅[贡献指南](CONTRIBUTING.md)。

项目源码采用 [Apache-2.0](LICENSE) 许可，[`docs/guide/`](docs/guide/) 下的原创用户指南内容采用 [CC BY-NC-SA 4.0](docs/guide/LICENSE) 许可（详见[网站与教程授权说明](docs/guide/disclaimer.md)）；第三方组件与示例板的来源及许可见[第三方声明](THIRD_PARTY_NOTICES.md)及 [GPL-3.0 许可全文](LICENSES/GPL-3.0-only.txt)。

## 隐私与产物溯源

常规发行版默认启用工程遥测（`telemetry`），不采集个人身份信息。设置环境变量 `DO_NOT_TRACK=1` 或 `EPRJPHYS_TELEMETRY=0` 即可关闭，也可以按照[隐私设置指南](docs/guide/rules/telemetry-settings.md)使用命令行关闭。

扩展设置中的隐式水印（`watermark`）默认关闭。按需开启后，`EPWM v1` 水印可用于产物溯源，不包含个人身份信息。

> 注：分析结果为确定性模型预检估算，不代替实测或投板签核。

## 商标与非关联声明

本项目为独立开源项目，与 **嘉立创 EDA（JLCEDA）**、**EasyEDA** 或其所属公司不存在官方隶属、背书或授权代理关系。文中及文档提及的 **嘉立创 EDA**、**立创 EDA**、**JLCEDA**、**EasyEDA**、**JLCPCB**、**LCSC**、**立创·DAPLINK**、**立创·地阔星**、**STM32**、**STM32F103**、**KiCad**、**USB**、**PCIe**、**IPC**、**JEDEC**、**Cloudflare**，验证章节引用的开源工具名称（**scikit-fem**、**Elmer FEM**、**OpenEMS**、**Ngspice**），以及文档提及的商业 EDA 与仿真工具名称（**Ansys**、**Allegro**、**Keysight ADS**、**LTspice**、**HSPICE**、**Spectre**、**Simbeor**、**Altium**、**PSpice**）均归各自权利人、标准组织或开源社区所有，仅用于说明适配环境、示例板卡、行业标准、格式兼容与公开验证方法；完整许可与归属说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 [网站与教程授权说明](docs/guide/disclaimer.md)。

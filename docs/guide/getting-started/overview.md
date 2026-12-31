# 1.1 软件简介 {#工具概述}

> 介绍 EprjPhys 的确定性板级物理求解定位、支持的 PCB 工程格式以及只读分析与事务写板机制。

## 1.1.1 功能概述 {#功能简介}

**EprjPhys** 是面向嘉立创 EDA 专业版的确定性板级物理预检与分析工作台，包含 9 个顶层功能工作区：物理预检、设计审查、硬件预检、版本与锁、质量趋势、铜层地回流扫描台、板级拓扑、合规认证与丝印标识、滤波计算与端口防护。

全部数值计算由本机或指定求解器引擎以确定性算法离线执行，不依赖公网算力或生成式模型推理。本教程统一以立创开源工程 **立创·DAPLINK仿真下载器** 作为演示板卡。

<!-- docs-media:begin id="getting_started_overview:overview" -->
![EprjPhys 工作台架构与立创·DAPLINK仿真下载器总览](../assets/getting-started/overview.png)
<!-- docs-media:end -->

> 图中展示左侧 9 个顶层工作区与全局「规则」入口、顶部设计上下文条、2.5D 物理求解主视口，以及底部引擎运行状态与本地缓存指示。

## 1.1.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **嘉立创 EDA 专业版扩展** | `顶部菜单 → EprjPhys → 打开面板` | 在 PCB 文档或首页唤起主工作台（工作区切换支持 `Alt+1` 至 `Alt+9`） |
| **CLI 命令行工具** | `eprjphys --help` | 适用于离线批处理、自动化脚本与持续集成流水线 |
| **MCP 工具集** | `eprjphys_*` | 供支持 MCP 协议的客户端调用板卡分析、对比与签核能力 |

## 1.1.3 选择工作区 {#操作步骤}

<span id="第二步-按研发阶段选用工作区"></span>

- [1.2 核心功能](features.md)

## 1.1.4 支持范围 {#参数与界面说明}

<span id="第一步-核对工程文件格式"></span>

- [1.3 工程文件格式](formats.md)

- [1.4 求解与写板边界](limits.md)

## 1.1.5 热图示例 {#结果解读与导出联动}

<!-- docs-media:begin id="getting_started_overview:overview_result" -->
![2.5D 物理场热图、核心指标卡与支路安全承载力列表](../assets/getting-started/overview-step-result.png)
<!-- docs-media:end -->

<span id="指标分析与优化建议"></span>

<span id="跨端一致性与离线交付"></span>

- [1.4 求解与写板边界](limits.md)

## 1.1.6 常见问题 {#注意事项与常见问题}

> [!NOTE]
> 本地引擎默认绑定 `http://127.0.0.1:49620`，停机控制接口带有 `X-EprjPhys-Control: stop` 请求头校验；如需连接局域网共享计算节点，可在设置抽屉中配置受信任的 `http(s)://host:port` 地址。

> [!TIP]
> 对未知实际工作电流的板卡做初步筛查时，可将电流输入框留空以运行安全承载力反推，待查阅器件数据手册或完成实测后再填入具体工作电流与封装功耗。 <!-- eds-allow: copy -->

<details>
<summary><strong>Q：未安装嘉立创 EDA 桌面客户端时，能否在浏览器在线版中使用？</strong></summary>

可以。打开嘉立创 EDA 专业版在线编辑器 `https://pro.lceda.cn/editor`，在扩展管理器中导入 `eprjphys.eext` 并开启「允许外部交互」权限，即可连接本机 `http://127.0.0.1:49620` 守护进程完成各项分析。
</details>

<details>
<summary><strong>Q：本地离线板文件（`.epro2` / `.epcb2`）支持哪些分析能力？</strong></summary>

本地 `.epro2`、`.eprj3` 与 `.epcb2` 文件可通过扩展面板「打开文件…」、CLI 或 MCP 运行物理预检、电源完整性、信号完整性、地回流扫描、版本审查与硬件预检，全程默认以只读方式执行。
</details>

---

## 1.1.7 相关教程 {#相关教程}

- [2.1 安装本地求解器](engine-setup.md)
- [2.2 安装扩展插件](install-and-menu.md)
- [3.1 首次物理预检](quickstart.md)
- [3.3 常用快捷键](shortcuts.md)
- [4.1 验证测试概览](accuracy-and-benchmarks.md)

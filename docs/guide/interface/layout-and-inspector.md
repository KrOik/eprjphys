# 5.1 主界面布局 {#工作台主界面布局}

> 介绍 EprjPhys 五区工作台结构、左侧 5 工作区导航栏与「工具」启动菜单、顶部设计上下文条、解析告警条以及底部状态栏与缩放控件。

## 5.1.1 功能概述 {#功能简介}

EprjPhys 扩展工作台采用统一的五区工程界面结构。在物理分析、设计审查、投板预检、版本管理 (Git)、质量趋势 5 个核心工作区以及底部 **「工具」** 菜单启动的专项工作台之间切换时，顶部设计上下文条、右上角主操作按钮位置、底部状态栏与右侧对象检查器保持一致的视觉与交互结构。

<!-- docs-media:begin id="interface_layout_and_inspector:overview" -->
![工作台五区布局、顶部上下文条与底部状态栏总览](../assets/interface/layout-and-inspector.png)
<!-- docs-media:end -->

> 图中依次标出：`①` 左侧 `48 px` 导航栏（5 个核心工作区与底部 **「规则」** / **「工具」** 入口）、`②` 顶部 `36 px` 设计上下文条、`③` `32 px` 工作区工具栏与右对齐主操作按钮、`④` 右侧可折叠对象检查器、`⑤` 底部 `26 px` 状态栏（引擎胶囊、缓存统计、界面缩放、**「快捷键 (?)」** 与 **「设置」** 入口）。

## 5.1.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 位置 | 说明 |
| --- | --- | --- |
| **打开工作台面板** | `顶部菜单 → EprjPhys → 打开面板` | 在嘉立创 EDA 专业版中唤起工作台主界面 |
| **返回 PCB 画布** | `顶部上下文条右侧 → 返回 PCB` | 隐藏工作台并保留当前工作区；再次从顶部 EprjPhys 菜单打开面板即可继续 |
| **核心工作区与工具箱** | `左侧导航栏 → 物理 / 审查 / 预检 / 版本 / 趋势` 与底部 **「规则」** / **「工具」** | 切换 5 个核心工作区（`Alt+1`–`Alt+5`）、设计规则弹窗或「工具」菜单中的专项分析与实用工具 |
| **界面缩放与快捷键** | `底部状态栏右侧 → − / 100% / +` 与 **「快捷键 (?)」** | 对应 `Ctrl+-`、`Ctrl+0`、`Ctrl++` 及 `?` / `Ctrl+/` 快捷键速查弹窗 |

## 5.1.3 操作步骤 {#操作步骤}

<span id="第一步-选择标准版或高级版工作台布局"></span> <!-- eds-allow: copy -->

### 5.1.3.1 使用左侧导航栏与工具箱切换工作区 {#使用左侧导航栏与工具箱切换工作区}

1. 点击左侧 `48 px` 导航栏上方的 5 个核心工作区图标（或按 `Alt+1` 至 `Alt+5`），在 **「物理」**、**「审查」**、**「预检」**、**「版本」** 与 **「趋势」** 之间切换。
2. 点击左侧导航栏底部的 **「规则」** 打开设计规则配置弹窗；点击 **「工具」** 展开分组启动菜单，按需切入专项工具：
   - **分析**：**「地回流分析」**（`Alt+6`）、**「板级拓扑」**（`Alt+7`）；
   - **交付物**：**「机械导出」**（3D 模型导出、顶/背板图纸与 1:1 尺寸预览）；
   - **实用工具**：**「合规丝印」**（`Alt+8`）、**「滤波与端口防护」**（`Alt+9`）。

| 入口与工作区名称 | 快捷入口与常用附加视图 |
| --- | --- |
| <svg data-icon="thermal" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13 13.5V5a3 3 0 0 0-6 0v8.5a5 5 0 1 0 6 0ZM10 8v9m7-12h3m-3 4h2m-2 4h3M9 17a1 1 0 1 0 2 0 1 1 0 1 0-2 0"/></svg> **物理**（`Alt+1`） | 从 [问题总览视图](../physics/tab-overview.md) 查看问题清单，或从顶栏 **「信号与回流 ▾」**、**「电源与改板 ▾」**、**「电源检查」** 与 **「更多 ▾」** 进入各专项视图 |
| <svg data-icon="review" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 5H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h3m8 0h3a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-3M12 2v20M7 9v5m10-4v5"/></svg> **审查**（`Alt+2`） | 在「对比设置」调整位移容差与图层筛选条件，支持 `[` / `]` 切换 ECN 条目 |
| <svg data-icon="signoff" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2 4 5v6q0 7 8 11 8-4 8-11V5ZM8 12l3 3 5-6"/></svg> **预检**（`Alt+3`） | 查看投板预检阻断项，或切换至单项检查、三维干涉核验与报告导出 |
| <svg data-icon="versions" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8v8m3 3q9 0 9-10M3 5a3 3 0 1 0 6 0 3 3 0 1 0-6 0M3 19a3 3 0 1 0 6 0 3 3 0 1 0-6 0M15 6a3 3 0 1 0 6 0 3 3 0 1 0-6 0"/></svg> **版本**（`Alt+4`） | 点击「分支与标签」展开侧栏，单击历史提交查看快照摘要与协作锁状态 |
| <svg data-icon="analytics" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 3v17h18M6 14l5-6 4 3 6-7m-5 0h5v5"/></svg> **趋势**（`Alt+5`） | 在「指标趋势」与「版本对比」视图间切换 |
| <svg data-icon="return" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 3v6M3 9h12M5 12h8M7 15h4M15 4a8 8 0 0 1-1 16H5m3-3-3 3 3 3"/></svg> **工具 → 地回流分析**（`Alt+6`） | 在「求解设置」配置扫频参数，展开场图后从「场图设置」调整色标与回放 |
| <svg data-icon="topology" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 9h6v6H2zM16 2h6v6h-6zM16 16h6v6h-6zM8 12h4V5h4m-4 7v7h4"/></svg> **工具 → 板级拓扑**（`Alt+7`） | 搜索或点选器件查看详情，或点击「通路与器件」展开目录列表 |
| <svg data-icon="export" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v12m0-12 4 4m-4-4-4 4"/><path d="M4 14v5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/></svg> **工具 → 机械导出** | 导出 3D 模型、顶/背板图纸并进行 1:1 尺寸预览 |
| <svg data-icon="silk" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 21h18M4 17v-2a3 3 0 0 1 3-3h2c2-2-1-4-1-6a4 4 0 1 1 8 0c0 2-3 4-1 6h2a3 3 0 0 1 3 3v2Z"/></svg> **工具 → 合规丝印**（`Alt+8`） | 在预览区右侧切换「放置」「矢量转换」「来源与记录」 |
| <svg data-icon="port" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 3v5m6-5v5M2 8h12v2a6 6 0 0 1-12 0ZM8 16v1a4 4 0 0 0 4 4h4a4 4 0 0 0 4-4V8"/></svg> **工具 → 滤波与端口防护**（`Alt+9`） | 在「响应曲线」与「电路原理图」间切换；端口防护区可查看推荐器件与版图要点 |

### 5.1.3.2 核对顶部设计上下文条状态 {#第二步-核对顶部设计上下文条状态}

<!-- docs-media:begin id="interface_layout_and_inspector:context_bar" -->
![顶部设计上下文条 7 个状态位特写](../assets/interface/layout-and-inspector-step-controls.png)
<!-- docs-media:end -->

从左至右查看顶部 `36 px` 设计上下文条，可确认当前分析绑定的工程版本与物理工况：

1. **工程连接按钮**：未绑定本地目录时显示 `未连接工程`，绑定后显示工程名称；单击打开 **「连接工程与求解器引擎」** 抽屉。
2. **板卡与铜层数**：例如 `立创·DAPLINK仿真下载器 · 4层`，指示当前加载的 PCB 文档名称与总铜层数。
3. **当前分支与修订号**：例如 `HEAD` 或 `main @a1b2c3d*`，指示硬件版本控制分支、短提交标识与未提交改动标记。
4. **对比基线**：默认显示 `基线 未选`，选定对比版本后显示 `对比 A <基线名>`，供设计审查与质量趋势模块引用。
5. **求解工况摘要**：例如 `工况 0.5 A · 3.3 V · 25 °C`，展示当前生效的总电流、标称电压与环境温度。
6. **二进制协作锁状态**：显示 `未加锁`、`<协作者> 持有` 或 `锁冲突`。
7. **画布变更提示**：当宿主 PCB 画布发生图元编辑后显示 **`⚠ 画布已变更`**，提示点击 **「重新同步」** 或重新执行 **「同步并检查」** 以同步新几何。

<span id="第三步-查看解析告警条与调整底部状态栏缩放"></span>

- [5.2 界面缩放](zoom.md)

## 5.1.4 参数说明 {#参数与界面说明}

### 5.1.4.1 五区界面结构说明 {#五区界面结构说明}

| 界面区域 | 界面位置与尺寸 | 功能说明 |
| --- | --- | --- |
| **左侧导航栏** | 面板最左侧（宽 `48 px`） | 切换 5 个核心工作区（**「物理」**、**「审查」**、**「预检」**、**「版本」**、**「趋势」**）以及底部的 **「规则」** 弹窗和 **「工具」** 启动菜单（带动态告警计数角标） |
| **顶部上下文条** | 面板顶部（高 `36 px`） | 汇总工程绑定、板卡层数、分支修订、对比基线、求解工况、协作锁与画布变更标记 |
| **工作区工具栏** | 主内容区上方（高 `32 px`） | 左侧展示当前工作区名称与说明，右侧放置次级菜单与主操作按钮 |
| **主视口与结果表** | 面板中央区域 | 上方渲染二维热图、对比画布或曲线图，下方承载分类数据表（支持拖拽分隔条调整比例，双击分隔条恢复默认高度） |
| **右侧对象检查器** | 面板右侧（宽 `320–360 px`） | 展示当前网络汇总指标或所选图元的判定凭据、优化建议与定位按钮，详见 [右侧对象检查器](object-inspector.md) |
| **底部状态栏** | 面板最下方（高 `26 px`） | 展示引擎状态胶囊、构建标识、内存缓存统计、计算进度条、缩放按钮、**「快捷键 (?)」** 与 **「设置」**（工作台设置）入口 |

<span id="底部状态栏控件说明"></span>

- [5.2 界面缩放](zoom.md)

## 5.1.5 结果解读 {#结果解读与导出联动}

### 5.1.5.1 配置建议 {#结果分析与配置建议}

- **左侧导航栏动态角标**：导航图标右上角的数字角标反映对应工作区当前检出的待核查问题数、签核阻断项数或未提交变更数，便于评估哪些模块仍需复核。
- **顶部 `⚠ 画布已变更` 标记**：表示宿主编辑器内的 PCB 走线、铺铜或过孔在最近一次同步之后发生了变动，当前热图与报表对应旧版几何快照；建议在读取导出报告或执行写板补丁前重新运行一次同步检查。
- **全宽工作台自适应空间**：切换至地回流（`Alt+6`）、板级拓扑（`Alt+7`）、丝印标识（`Alt+8`）或滤波与端口防护（`Alt+9`）四个独立工作台时，主内容区自动扩展至全宽区域，为频域多子图、拓扑连接图与丝印仿真画布提供完整视口。

## 5.1.6 常见问题 {#注意事项与常见问题}

> [!TIP]
> 在入门熟悉阶段或常规单屏画板时，可点击右侧对象检查器标题栏的 **「›」** 按钮将其折叠以扩大中央画布视口，并按 `?` 或点击底部状态栏 **「快捷键 (?)」** 随时查阅快捷操作。

<details>
<summary><strong>Q：如何找到「地回流分析」「板级拓扑」「机械导出」「合规丝印」和「滤波与端口防护」？</strong></summary>

点击左侧导航栏底部的 **「工具」** 按钮即可展开分组菜单，也可在面板获得焦点时直接按 `Alt+6` 至 `Alt+9` 切入对应的分析与实用工具。
</details>

<details>
<summary><strong>Q：底部状态栏出现 <code>DEV</code> 胶囊代表什么含义？</strong></summary>

`DEV` 胶囊表示当前加载的扩展包或连接的后端引擎属于本地开发或内部测试构建（版本号通常带有 `-dev` 后缀），用于同正式签名发行版区分，不影响本地确定性求解功能。
</details>

---

## 5.1.7 相关教程 {#相关教程}

- [5.3 对象检查器](object-inspector.md)
- [6.1 连接在线工程](connect-and-sync.md)
- [5.4 面板偏好设置](panel-preferences.md)
- [7.1 查看引擎状态](engine-modal.md)
- [3.3 常用快捷键](../getting-started/shortcuts.md)

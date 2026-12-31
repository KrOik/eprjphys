# 26.1 编辑单个标识 {#单标模式标识编辑}

> 在 7 个分类与 37 个纯矢量标识中检索标志，快速设定放置高度，配置参数化印章、铭牌、二维码、条形码。

## 26.1.1 功能概述 {#功能简介}

「丝印」工作台内置 37 个纯矢量标识：26 个标准参考矢量标志、9 个参数化工程印章/铭牌模板、2 个离线二维码与条形码生成器。在默认的「单标模式」下，可按分类或关键字查找标识，编辑动态参数，并在实板图上预览尺寸与线宽。

<!-- docs-media:begin id="silkscreen_single_and_parametric:overview" -->
![合规认证与丝印标识工作台单标模式与内置标识库](../assets/silkscreen/library-and-single-mode.png)
<!-- docs-media:end -->

## 26.1.2 功能入口 {#功能入口}

- **左侧导航栏**：点击「丝印」（快捷键 `Alt+8`），默认进入「单标模式」。
- **顶部菜单**：「EprjPhys → 打开面板」，再点击「丝印」。
- **CLI / MCP**：仅提供图形界面交互。

## 26.1.3 操作步骤 {#操作步骤}

### 26.1.3.1 检索目标标识 {#按关键字与分类页签检索目标标识}

1. 打开目标工程并同步 PCB，点击左侧「丝印」，顶栏默认激活「单标模式」。
2. 在左侧搜索框（占位提示：`搜索 CE / RoHS / ESD / 二维码 / 条形码…`）输入中文名、英文缩写或标准代号（如 `ISO 7010`、`IEC 60417`、`SJ/T 11364`）。
3. 点击「全部」或 7 个分类页签（`区域认证`、`环保废弃`、`ESD 与安全`、`QC 与 ISO`、`工艺与铭牌`、`二维码/条形码`、`自定义图片`）筛选浏览。
4. **跨分类检索跳转**：当前分类内无匹配项但其他分类存在结果时，列表区域会显示「查看全部分类的 N 项结果」按钮。点击后保留原关键词直接切到全部分类查看。

<!-- docs-media:begin id="silkscreen_single_and_parametric:step_controls" -->
![单标模式、关键字搜索框与分类页签特写](../assets/silkscreen/library-and-single-mode-step-controls.png)
<!-- docs-media:end -->

### 26.1.3.2 设定放置高度

在右侧放置参数区提供 **「2 mm」「4 mm」「6 mm」** 三个快捷高度按钮。点击任一按钮后，标识高度立即设为对应数值，宽度按原始宽高比自动缩放，估算最小线宽同步更新。

### 26.1.3.3 编辑参数化印章 {#编辑参数化工程印章与铭牌模板}

1. 单击左侧标识卡片载入中央预览区，底部状态行显示标识名称、标准代号、建议最小高度、用途说明。

<!-- docs-media:begin id="silkscreen_single_and_parametric:step_action" -->
![内置标识库卡片网格与组合追加按钮特写](../assets/silkscreen/library-and-single-mode-step-action.png)
<!-- docs-media:end -->

2. 选中参数化模板（如 `QC PASS 质检圆章`、`QUALITY TEST PASS 检章`、`自定义 ISO 体系标`、`IPC-A-610 工艺等级`、`动态板卡铭牌`）时，中央下方展开「标识参数」表单。以 `QC PASS 质检圆章` 为例，将主标题设为 `DAPLINK QC`、日期设为 `2026-12`，画布生成 `6.00 × 6.00 mm` 矢量圆章（估算最小线宽 `0.180 mm`）。

<!-- docs-media:begin id="silkscreen_single_and_parametric:qc_pass" -->
![单标模式 QC PASS 参数化圆章预览实拍](../assets/silkscreen/v2-silk-qc-pass.png)
<!-- docs-media:end -->

### 26.1.3.4 配置二维码与条形码 {#配置自定义二维码与条形码参数}

- **「自定义二维码」**：可选 7 类模板（文本、网址、设备/资产铭牌、名片、Wi-Fi 配网、电话/邮箱、批次/追溯码），支持 5 种图文排版（`仅码`、`码上文下`、`码下文上`、`左码右文 (铭牌)`、`右码左文`）、4 档容错等级（`L 7%` / `M 15%` / `Q 25%` / `H 30%`）、静区留白（`4` / `2` / `0` 模块）、外框样式、`正常丝印` 或 `反白底框 (深色板推荐扫码)`。
- **「自定义条形码」**：支持 `Code 128`、`Code 39`、`EAN-13`（自动补校验位），可调排版、明文 HRI、条码高度、条宽倍率（`1×` / `1.5×` / `2×`）、静区、外框、极性。

<!-- docs-media:begin id="silkscreen_single_and_parametric:qr_barcode" -->
![资产铭牌二维码与 Code 128 条形码参数编辑实拍](../assets/silkscreen/v2-silk-qr-barcode.png)
<!-- docs-media:end -->

## 26.1.4 内置标识清单 {#参数与界面说明}

### 26.1.4.1 分类明细 {#_7-个分类页签与-37-个内置标识明细}

- **区域认证（9 项）**：`CE 认证`（5 mm）、`CCC 中国强制认证`（5 mm）、`UL 列名认证`（4 mm）、`UR 元件认可`（4 mm）、`FCC 认证`（4 mm）、`UKCA 英国认证`（5 mm）、`PSE 菱形认证`（5 mm）、`PSE 圆形认证`（4 mm）、`EAC 欧亚认证`（5 mm）。
- **环保废弃（5 项）**：`WEEE 禁止丢弃垃圾桶`（7 mm）、`RoHS 环保合规`（4 mm）、`中国 RoHS 绿色 e`（5 mm）、`中国 RoHS 环保年限 50`（5 mm）、`可回收循环标志`（5 mm）。
- **ESD 与安全（10 项）**：`ESD 静电敏感警示`（5 mm）、`禁止触碰`（5 mm）、`高压触电危险`（5 mm）、`高温烫伤警示`（5 mm）、`激光辐射警示`（5 mm）、`通用注意警示`（4 mm）、`请查阅说明书`（5 mm）、`PE 保护接地`（3.5 mm）、`Class II 双重绝缘`（4 mm）、`仅限室内使用`（4 mm）。
- **QC 与 ISO（6 项）**：`ISO 地球标志`（5 mm）、`QC PASS 质检圆章`（6 mm）、`QUALITY TEST PASS 检章`（6 mm）、`自定义 ISO 体系标`（6 mm）、`UL 94V-0 阻燃等级`（4 mm）、`IPC-A-610 工艺等级`（5 mm）。
- **工艺与铭牌（5 项）**：`OSHW 开源硬件`（5 mm）、`SMT 过炉方向`（3.5 mm）、`Pin 1 极性定位标`（2 mm）、`拆封保修失效`（5 mm）、`动态板卡铭牌`（8 mm）。
- **二维码/条形码（2 项）**：`自定义二维码`（ISO/IEC 18004 V1–V15，10 mm）、`自定义条形码`（Code 128 / Code 39 / EAN-13，8 mm）。
- **自定义图片（入口）**：导入本地 `PNG / JPG / SVG` 转单色丝印矢量，见 [26.3 图片矢量化](custom-image-vectorize.md)。

## 26.1.5 结果解读 {#结果解读与导出联动}

<!-- docs-media:begin id="silkscreen_single_and_parametric:step_result" -->
![单标实板预览选框与底部标准代号摘要特写](../assets/silkscreen/library-and-single-mode-step-result.png)
<!-- docs-media:end -->

- **编码矩阵摘要**：「标识参数」顶部展示二维码版本、尺寸、容错等级（如 `QR V3 · 29×29 · ECC M`），或条码制式、总模块数（如 `CODE128 · 112 模块`）与完整载荷。
- **最小尺寸阈值**：合规认证标志（如 CE ≥ 5 mm、WEEE ≥ 7 mm、UKCA ≥ 5 mm）及条码（二维码 ≥ 10 mm、条形码 ≥ 8 mm）均有下限要求。线宽估算低于 `0.15 mm` 时调大高度或精简文本。
- **深色板扫码极性**：绿油、黑油、蓝油板放置白色条码时，建议选用「反白底框 (深色板推荐扫码)」并保留 2–4 模块静区留白。

## 26.1.6 常见问题 {#注意事项与常见问题}

> [!WARNING]
> 内置标志仅供丝印排版参考。涉及法规强制认证或注册商标（CE、FCC、UL、UR、CCC、UKCA、PSE、EAC、ISO 等），取得对应证书或授权后方可印制。

> [!TIP]
> 单标模式下点击任意卡片右上角的 **`+`** 按钮，可切到 [26.2 组合丝印条](strip-mode-and-presets.md) 并将该标识追加至末尾。

<details>
<summary>Q1：切换其他标识后再切回「动态板卡铭牌」，原文本是否保留？</summary>

会保留。工作台在当前会话内按标识 ID 单独缓存每个参数化模板的输入内容。
</details>

<details>
<summary>Q2：选择 EAN-13 时为什么仅接受 12 位或 13 位数字？</summary>

`EAN-13` 为定长纯数字商品条码。输入 12 位数字时自动计算并补齐第 13 位校验位。需要编码字母或变长序列号时改用 `Code 128`。
</details>

## 26.1.7 相关教程 {#相关教程}

- [26.2 组合丝印条](strip-mode-and-presets.md)
- [26.3 图片矢量化](custom-image-vectorize.md)
- [26.4 阻焊色预览](preview-export-and-extlink.md)
- [26.5 导出丝印](silkscreen-file-export.md)
- [26.6 放置到 PCB](silkscreen-pcb-place.md)

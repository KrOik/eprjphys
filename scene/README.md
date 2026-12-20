# EprjPhys 宣传首页

站点根路径 `/` 展示五项功能。滚轮、触控板、滑动、底部导航和方向键都能切换中央展示区。Home 和 End 直达首末项。左下角显示当前功能的软件截图，点缩略图查看原图。点加号放大镜聚焦关键区域，点减号放大镜还原。放大后可以拖动或用方向键平移，Esc 关闭弹窗。

「快速上手」直接打开 `/getting-started/quickstart.html`。原指南首页保留在 `/guide/`，文档导航栏的「首页」和品牌标志返回宣传页。

## 发布静态站

仓库根目录的 `netlify.toml` 已指向 `docs/guide`。在完整仓库中执行以下命令即可构建整站。网站构建只需安装文档站的依赖。

```sh
cd docs/guide
npm ci
npm run docs:build
npm run docs:preview
```

将 `docs/guide/.vitepress/dist/` 的**全部内容**部署到域名根目录。压缩包 `scene/EprjPhys-site.zip` 已按这个结构打包，解压后顶层包含 `index.html`、`guide/`、`getting-started/`、`assets/` 等文件和目录。建议让 HTML 每次重新验证缓存，带哈希的静态资源可长期缓存。

`.vitepress/landing.mts` 在 VitePress 渲染完成后打包 `scene/index.html`，将首页资源放入 `assets/home/`。首页按需加载截图和三维模型，指南的主题与搜索索引仅在进入文档后加载。从源码部署时必须同时保留 `scene/` 的页面源码、`media/` 及 `docs/guide/`。仅含文档的镜像会沿用原指南首页。

## 本机开发与离线预览

在仓库根目录使用 Node.js 22 和 npm。已安装指南依赖时可省略第一条命令。

```sh
npm ci --prefix docs/guide
cd scene
npm ci
npm run dev
```

- `npm run build` 更新整站产物、`scene/Display.html` 和 `scene/dist/`。运行 `npm run preview` 在本机预览完整静态站。
- `Display.html` 可直接双击查看五项功能。离线阅读指南时需保留旁边的 `dist/`，也可单独复制整个 `scene/dist/` 文件夹并双击其中的 `index.html`。离线文章从本次构建生成，保留正文、配图和目录。站内搜索在网页版提供。GitHub 和下载链接需要联网。
- `npm test` 会重新构建并验证单屏布局、首屏资源、触摸和滚轮切换、缩放、指南跳转和离线阅读。首次使用时执行 `npx playwright install chromium`。

## 交付文件

`preview.png`、`preview-mobile.png` 和 `preview-viewer*.png` 为预览图，`showcase.mp4` 为交互录屏。`EprjPhys-artwork.zip` 另存五组透明 PNG 和可编辑的 Blender 工程。压缩包、预览图和录屏对应交付时的内容，不参与网页加载。

## 更新内容

`index.html` 按顺序放置五个 `.slide` 和对应的导航按钮。每个 `template` 保存界面截图、小标题、说明正文和 `data-focus`，后者按图片宽高比例指定放大中心。替换主图时一并更新 `media/boards`、`media/thumbs` 和 `style.css` 中该功能的标注坐标。

三维电路板是功能示意图。数字和截图来自 v0.4 开发版的立创 DAPLINK 示例工程，反映各自的预检工况。已发布版本的功能和界面可能有所不同。下表的源文件路径均相对 `docs/guide/assets`。

| 功能 | 示例截图 |
| --- | --- |
| 电热预检 | `physics/v2-3v3-thermal-80c.png` |
| 地回流分析 | `gnd-return/v2-gnd-sweep-300mhz.png` |
| 信号完整性 | `signal-integrity/impedance-tables-step-live.png` |
| 版本对比 | `review/v2-diff-swipe.png` |
| 硬件签核 | `signoff/v2-tapeout-overview.png` |

Web 版首先加载电热主图和对应的界面缩略图，空闲时预取相邻功能的图片。只有点击缩略图才会加载对应的高清截图。更新 `media/screens` 中的截图时，同步替换 `media/previews` 中的 396 像素宽 WebP 缩略图，保持同名。桌面端首次移动指针后，Web Worker 才启动 Three.js 手套模型。浏览器不支持离屏 WebGL、开启节流模式或偏好减少动态效果时保留静态姿态。

标题使用 Noto Serif SC 600 的本地字形子集，许可证见 `media/OFL.txt`。改动标题时请同步更新字形子集。构建产物包含字体和 Three.js 的许可证。

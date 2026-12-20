import { copyFileSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, posix } from 'node:path'
import { load } from 'cheerio'

// VitePress uses root-relative URLs and ES modules. For double-click previews
// reuse its rendered articles and theme, with relative links and no hydration.
export function buildReader(source, target) {
  const pages = readdirSync(source, { recursive: true })
    .filter(name => name.endsWith('.html'))
    .map(name => name.replaceAll('\\', '/'))
  const images = new Set()
  let stylesheet
  for (const file of pages) {
    if (['index.html', 'guide/index.html', '404.html'].includes(file)) continue
    const $ = load(readFileSync(join(source, file), 'utf8'))
    const content = $('.vp-doc, .eprj-doc-disclaimer')
    if (!content.length) throw new Error('Missing guide content in ' + file)
    stylesheet ??= $('link[rel~="stylesheet"][href^="/assets/style."]').attr('href')
    const prefix = '../'.repeat(file.split('/').length - 1)
    content.find('button.copy, .header-anchor').remove()
    content.find('a[href^="/"]').each((_, node) => {
      const link = $(node).attr('href')
      if (link.startsWith('//')) return
      const [path, hash] = link.slice(1).split('#')
      const destination = !path ? 'index.html' : path === 'guide/' ? 'SUMMARY.html'
        : posix.extname(path) ? path : path + '.html'
      $(node).attr('href', prefix + destination + (hash ? '#' + hash : ''))
    })
    content.find('img[src^="/assets/"]').each((_, node) => {
      const path = $(node).attr('src').slice(1)
      if (posix.normalize(path) !== path) throw new Error('Unexpected image path ' + path)
      images.add(path)
      const src = prefix + path
      const image = $(node).attr('src', src)
      if (!image.parents('a').length) image.wrap($('<a>').attr('href', src))
    })
    const html = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${$('title').html()}</title><link rel="stylesheet" href="${prefix}reader.css"></head>
<body><header><a href="${prefix}index.html">← EprjPhys 首页</a>
<a href="${prefix}SUMMARY.html">指南目录</a></header>
<main>${$.html(content)}</main></body></html>`
    const destination = join(target, file)
    mkdirSync(dirname(destination), { recursive: true })
    writeFileSync(destination, html)
  }
  for (const path of images) {
    const dest = join(target, decodeURIComponent(path))
    mkdirSync(dirname(dest), { recursive: true })
    copyFileSync(join(source, decodeURIComponent(path)), dest)
  }
  const css = readFileSync(join(source, stylesheet), 'utf8').replace(/@font-face\s*\{[^}]*\}/g, '')
  writeFileSync(join(target, 'reader.css'), css + `
    body { margin: auto; max-width: 960px; padding: 0 5% 64px; box-sizing: content-box }
    header { display: flex; justify-content: space-between; padding: 22px 0;
      border-bottom: 1px solid var(--vp-c-divider); margin-bottom: 36px;
      color: var(--vp-c-brand-1); font-size: 15px; font-weight: 600 }
    header a:hover { text-decoration: underline }
    .vp-doc table { display: block; overflow-x: auto }
    .vp-doc img { cursor: pointer }
    .vp-doc :not(pre) > code { color: #1d4ed8 }
    .vp-doc div[class*="language-"] > span.lang { color: #545965 }
    .vp-doc pre code .line > span { color: #303845 !important }
  `)
}

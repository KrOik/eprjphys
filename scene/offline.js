import { readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { build } from 'vite'
import { buildReader } from './offline-guide.js'

// The normal Vite build stays code-split for the web. Create a separate,
// portable file that also works over file:// without a server or a network.
const { output } = await build({
  base: './',
  logLevel: 'error',
  resolve: {
    alias: { './stage.js?worker': fileURLToPath(new URL('./stage.js', import.meta.url)) + '?worker&inline' },
  },
  build: {
    write: false,
    assetsInlineLimit: () => true,
    modulePreload: false,
    rollupOptions: { output: { inlineDynamicImports: true } },
  },
})
const html = output.find(item => item.fileName === 'index.html').source
const js = output.find(item => item.isEntry).code.replaceAll('</script', '<\\/script')
const css = output.find(item => item.fileName.endsWith('.css')).source
const icon = Buffer.from(output.find(item => /icon-64.*\.png$/.test(item.fileName)).source)
function extractThirdPartyNotice(noticesText, heading) {
  const escaped = heading.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const match = noticesText.match(
    new RegExp(`##\\s+\\d+\\.\\s+${escaped}[\\s\\S]*?\`\`\`text\\r?\\n([\\s\\S]*?)\\r?\\n\`\`\``),
  )
  if (!match) {
    throw new Error(`Missing third-party notice section for ${heading} in THIRD_PARTY_NOTICES.md`)
  }
  return `=== ${heading} ===\n${match[1].trim()}`
}

const notices = readFileSync('../THIRD_PARTY_NOTICES.md', 'utf8')
const licenses = [
  readFileSync('node_modules/three/LICENSE', 'utf8').trim(),
  readFileSync('media/OFL.txt', 'utf8').trim(),
  extractThirdPartyNotice(notices, '@tscircuit/circuit-to-canvas'),
  extractThirdPartyNotice(notices, 'InteractiveHtmlBom'),
].join('\n\n') + '\n'
const offline = html
  .replace(/href="\.\/assets\/[^"]+\.png"/, () => 'href="data:image/png;base64,' + icon.toString('base64') + '"')
  .replace(/<link [^>]*rel="preload"[^>]*>/g, '')
  .replace(/<link [^>]*href="[^"]+\.css"[^>]*>/, () => '<style>' + css + '</style>')
  .replace(/<script [^>]*src="[^"]+\.js"[^>]*><\/script>/, () => '<script type="module">' + js + '</script>')

if (/(?:src|href)="\.\/assets\//.test(offline)) throw Error('Unbundled file in offline display')
buildReader('../docs/guide/.vitepress/dist', 'dist')
const page = offline + '\n<!--\n' + licenses + '\n-->\n'
writeFileSync('dist/index.html', page)
writeFileSync('dist/licenses.txt', licenses)
writeFileSync('Display.html', page.replace('href="./getting-started/', 'href="./dist/getting-started/'))

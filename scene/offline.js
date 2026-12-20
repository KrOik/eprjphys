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
const licenses = ['node_modules/three/LICENSE', 'media/OFL.txt']
  .map(path => readFileSync(path, 'utf8')).join('\n')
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

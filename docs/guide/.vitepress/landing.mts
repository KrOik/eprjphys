import { existsSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { build, type Plugin } from 'vite'

// Use the guide's dependencies so a clean Netlify build only needs npm ci in
// docs/guide. Keep the document viewer, search and their CSS off the homepage.
const root = fileURLToPath(new URL('../../../scene/', import.meta.url))
// Documentation-only checkouts can still serve their original homepage.
export const hasLanding = existsSync(resolve(root, 'index.html'))
if (!hasLanding && process.env.EPRJPHYS_REQUIRE_LANDING === '1') {
  throw new Error(`Missing root landing page at ${resolve(root, 'index.html')}`)
}
const three = dirname(createRequire(import.meta.url).resolve('three'))
const assetsDir = 'assets/home'

const repoRoot = fileURLToPath(new URL('../../../', import.meta.url))

function extractThirdPartyNotice(noticesText: string, heading: string): string {
  const escaped = heading.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const match = noticesText.match(
    new RegExp(`##\\s+\\d+\\.\\s+${escaped}[\\s\\S]*?\`\`\`text\\r?\\n([\\s\\S]*?)\\r?\\n\`\`\``),
  )
  if (!match) {
    throw new Error(`Missing third-party notice section for ${heading} in THIRD_PARTY_NOTICES.md`)
  }
  return `=== ${heading} ===\n${match[1].trim()}`
}

async function bundle(outDir?: string) {
  const result = await build({
    root,
    configFile: false,
    publicDir: false,
    base: './',
    logLevel: 'error',
    resolve: { alias: { three: resolve(three, 'three.module.js') } },
    build: { outDir, assetsDir, write: !!outDir, emptyOutDir: false },
    plugins: [{
      name: 'home-licenses',
      generateBundle() {
        const notices = readFileSync(resolve(repoRoot, 'THIRD_PARTY_NOTICES.md'), 'utf8')
        const source = [
          readFileSync(resolve(three, '../LICENSE'), 'utf8').trim(),
          readFileSync(resolve(root, 'media/OFL.txt'), 'utf8').trim(),
          extractThirdPartyNotice(notices, '@tscircuit/circuit-to-canvas'),
          extractThirdPartyNotice(notices, 'InteractiveHtmlBom'),
        ].join('\n\n') + '\n'
        this.emitFile({ type: 'asset', fileName: 'licenses.txt', source })
      },
    }],
  })
  if (!('output' in result)) throw new Error('Expected a single homepage bundle')
  return result.output
}

export async function buildLanding({ outDir }: { outDir: string }) {
  await bundle(outDir)
}

// In docs:dev, serve the same standalone entry as in the published site.
// No navigation through an iframe and no second HTTP server are needed.
export function landingDev(): Plugin {
  return {
    name: 'eprjphys-landing',
    apply: 'serve',
    configureServer(server) {
      let pending: ReturnType<typeof bundle> | undefined
      const invalidate = () => {
        pending = undefined
        server.ws.send({ type: 'full-reload', path: '/' })
      }
      server.watcher.add([resolve(root, '*.js'), resolve(root, 'index.html'), resolve(root, 'style.css'), resolve(root, 'media')])
      server.watcher.on('change', path => { if (path.startsWith(root)) invalidate() })
      server.middlewares.use(async (req, res, next) => {
        const url = (req.url || '/').split('?')[0]
        const name = url === '/' ? 'index.html' : url.slice(1)
        if (name !== 'index.html' && name !== 'licenses.txt' && !name.startsWith(assetsDir + '/')) return next()
        try {
          const asset = (await (pending ??= bundle())).find(item => item.fileName === name)
          if (!asset) return next()
          const types: Record<string, string> = {
            html: 'text/html; charset=utf-8', css: 'text/css', js: 'text/javascript',
            svg: 'image/svg+xml', webp: 'image/webp', png: 'image/png', ico: 'image/x-icon',
            woff2: 'font/woff2', txt: 'text/plain; charset=utf-8',
          }
          res.setHeader('Content-Type', types[name.split('.').pop()!] || 'application/octet-stream')
          res.end(asset.type === 'asset' ? asset.source : asset.code)
        } catch (error) {
          pending = undefined
          next(error)
        }
      })
    },
  }
}

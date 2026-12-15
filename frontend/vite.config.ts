import { defineConfig, type Plugin } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'
import path from 'node:path'
import fs from 'node:fs'

function localArticleFiles(): Plugin {
  const data = path.resolve(__dirname, '../data')
  return {
    name: 'local-article-files',
    configureServer(server) {
      server.middlewares.use('/data', (request, response) => {
        const filename = (request.url || '').split('?')[0]!.slice(1)
        const index = ['message_info.json', 'name2fakeid.json'].includes(filename)
        const cover = /^covers\/[a-zA-Z0-9_-]{1,240}\.jpg$/.test(filename)
        if (!index && !cover) { response.statusCode = 404; response.end(); return }
        fs.readFile(path.join(data, filename), (err, bytes) => {
          if (err) { response.statusCode = 404; response.end(); return }
          response.setHeader('Content-Type', index ? 'application/json; charset=utf-8' : 'image/jpeg')
          response.setHeader('Cache-Control', 'private, no-store')
          response.end(bytes)
        })
      })
    },
  }
}

function hostedIcons(): Plugin {
  return {
    name: 'hosted-icons',
    apply: 'build',
    generateBundle() {
      const logo = 'b612-planet.svg'
      const files = [
        'manifest.webmanifest', 'apple-touch-icon.png', 'pwa-192.png', 'pwa-512.png',
        'favicon.ico', 'b612-favicon.png', 'b612-xiaop.webp', logo,
      ]
      for (const fileName of files) {
        const source = fs.readFileSync(path.resolve(__dirname, 'public', fileName))
        this.emitFile({ type: 'asset', fileName, source })
        // 已打开的旧版页面仍会从旧地址读取页头图标。
        if (fileName === logo) {
          for (const old of ['vite.svg', 'wxcollect-orbit-v1.svg']) {
            this.emitFile({ type: 'asset', fileName: old, source })
          }
        }
        if (fileName === 'b612-favicon.png') {
          this.emitFile({ type: 'asset', fileName: 'wxcollect-orbit-v1-32.png', source })
        }
      }
    },
  }
}

export default defineConfig(({ mode, command }) => ({
  publicDir: mode === 'b612' && command === 'build' ? false : 'public',
  plugins: [vue(), tailwindcss(), mode === 'b612' ? hostedIcons() : localArticleFiles()],
  resolve: { alias: { '@': path.resolve(__dirname, './src') } },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8000',
      ...(mode === 'b612' ? { '/data': 'http://127.0.0.1:8000' } : {}),
    },
  },
}))

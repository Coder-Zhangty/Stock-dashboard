import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'

function refreshConflatedSeriesViewport(): Plugin {
  return {
    name: 'lightweight-charts-5.3-viewport-invalidation',
    enforce: 'pre',
    transform(source, id) {
      const path = id.split('?', 1)[0]
      const match = /[/\\]lightweight-charts[/\\]dist[/\\]lightweight-charts\.(development|production)\.mjs$/.exec(path)
      if (!match) return
      // In 5.3.0 the raw items can change size before the next chart invalidation. Hit-testing
      // runs synchronously during a zoom and must recalculate the bounds for the new items.
      const [before, after] = match[1] === 'production'
        ? ['i!==this.Bg&&(this.Rg=!0,this.Bg=i)', 'i!==this.Bg&&(this.Rg=!0,this.Tg=!0,this.Bg=i)']
        : ['if (currentConflationKey !== this._private__lastConflationKey) {',
          'if (currentConflationKey !== this._private__lastConflationKey) {\n            this._internal__invalidated = true;']
      if (source.split(before).length !== 2) this.error('Unexpected Lightweight Charts renderer; review the viewport invalidation patch')
      return { code: source.replace(before, after), map: null }
    },
  }
}

export default defineConfig({
  plugins: [refreshConflatedSeriesViewport(), react()],
  optimizeDeps: { exclude: ['lightweight-charts'] },
  build: {
    rolldownOptions: {
      input: ['index.html', 'intro/index.html'],
    },
  },
  server: {
    port: 5174,
    proxy: {
      '/api/ws': {
        target: 'ws://127.0.0.1:8021',
        ws: true,
      },
      '/api/cloud-workspace/socket': {
        target: 'ws://127.0.0.1:8021',
        ws: true,
      },
      '/api': {
        target: 'http://127.0.0.1:8021',
        changeOrigin: true,
      },
    },
  },
})

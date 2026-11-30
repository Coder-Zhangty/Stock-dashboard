import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'

function patchChartRenderer(): Plugin {
  return {
    name: 'lightweight-charts-5.3-renderer-fixes',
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
      const patch = (search: string, replacement: string) => {
        if (source.split(search).length !== 2) this.error('Unexpected Lightweight Charts 5.3 renderer; revisit its version-locked patches')
        source = source.replace(search, replacement)
      }
      patch(before, after)
      // 5.3's public getter converts log ranges back to prices, while its setter
      // writes raw coordinates. Keep the pair symmetric for price-axis wheel zoom.
      if (match[1] === 'production') {
        patch('this.setAutoScale(!1),this.Ki().Ko(new wt(t.from,t.to))',
          'this.setAutoScale(!1);const s=this.Ki(),r=new wt(t.from,t.to);s.Ko(s.ro()?vi(r,s.ao()):r)')
      } else {
        patch('this._private__priceScale()._internal_setCustomPriceRange(new PriceRangeImpl(range.from, range.to));',
          'const scale = this._private__priceScale(); const next = new PriceRangeImpl(range.from, range.to); scale._internal_setCustomPriceRange(scale._internal_isLog() ? convertPriceRangeToLog(next, scale._internal_getLogFormula()) : next);')
      }
      // series.update still performs all DataLayer/time-scale work for every point. Defer
      // redundant pane autoscale and crosshair recalculation until an explicit synchronous batch ends.
      if (match[1] === 'production') {
        const sideEffects = 'this.Qt().Ea(s),this.Qt().Ra(this),this.Qt().Da(),this.Qt().wr()'
        patch(sideEffects, `this.Qt().__rtBatch||(${sideEffects})`)
        patch('Cb(t){const i=this._v.Qt();', `batchLiveUpdates(fn){const m=this._v.Qt();if(m.__rtBatch)return fn();m.__rtBatch=true;try{return fn()}finally{m.__rtBatch=false;m.Et().dc();m.Lc();m.wr()}}Cb(t){const i=this._v.Qt();`)
        patch('i.Et().dc(),i.Lc()}Pb(t)', 'i.__rtBatch||(i.Et().dc(),i.Lc())}Pb(t)')
      } else {
        const sideEffects = `this._internal_model()._internal_recalculatePane(sourcePane);
        this._internal_model()._internal_updateSource(this);
        this._internal_model()._internal_updateCrosshair();
        this._internal_model()._internal_lightUpdate();`
        patch(sideEffects, `if (!this._internal_model().__rtBatch) { ${sideEffects} }`)
        patch('    _private__sendUpdateToChart(update) {', `    batchLiveUpdates(fn) {
        const model = this._private__chartWidget._internal_model();
        if (model.__rtBatch) return fn();
        model.__rtBatch = true;
        try { return fn(); } finally {
            model.__rtBatch = false;
            model._internal_timeScale()._internal_recalculateIndicesWithData();
            model._internal_recalculateAllPanes();
            model._internal_lightUpdate();
        }
    }
    _private__sendUpdateToChart(update) {`)
        const commit = `model._internal_timeScale()._internal_recalculateIndicesWithData();
        model._internal_recalculateAllPanes();`
        patch(commit, `if (!model.__rtBatch) { ${commit} }`)
      }
      return { code: source, map: null }
    },
  }
}

export default defineConfig({
  plugins: [patchChartRenderer(), react()],
  optimizeDeps: { exclude: ['lightweight-charts'] },
  build: {
    rolldownOptions: {
      input: ['index.html', 'intro/index.html'],
    },
  },
  server: {
    port: 5174,
    headers: {
      'Cross-Origin-Opener-Policy': 'same-origin',
      'Cross-Origin-Embedder-Policy': 'require-corp',
    },
    proxy: {
      '/api/v1/market/stream': { target: 'ws://127.0.0.1:8021', ws: true },
      '/api/v1/market/study-stream': { target: 'ws://127.0.0.1:8021', ws: true },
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

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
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
      '/api': {
        target: 'http://127.0.0.1:8021',
        changeOrigin: true,
      },
    },
  },
})

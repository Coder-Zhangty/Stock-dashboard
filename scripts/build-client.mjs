import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { resolve } from 'node:path'

const root = fileURLToPath(new URL('..', import.meta.url))
const target = process.argv[2]
if (!['desktop', 'mobile'].includes(target)) throw new Error('Expected a native client build target.')
const origin = new URL(process.env.VITE_API_BASE_URL || 'https://trading.hyeroomy.com')
if (origin.protocol !== 'https:' || origin.username || origin.password || origin.pathname !== '/' || origin.search || origin.hash)
  throw new Error('Set VITE_API_BASE_URL to the HTTPS gateway origin.')
const frontend = resolve(root, 'frontend')
const result = spawnSync(process.execPath, [resolve(frontend, 'node_modules/vite/bin/vite.js'), 'build',
  '--outDir', resolve(root, 'apps', target, 'dist'), '--emptyOutDir'], {
  cwd: frontend, stdio: 'inherit', env: { ...process.env, VITE_API_BASE_URL: origin.origin, VITE_NATIVE_TARGET: target },
})
if (result.error) throw result.error
process.exitCode = result.status ?? 1

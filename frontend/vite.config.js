import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

if (process.env.VERCEL === '1' && !process.env.VITE_API_URL) {
  throw new Error('Set VITE_API_URL to the deployed Django API base URL before deploying the frontend.')
}

if (process.env.VERCEL === '1') {
  const uploadLimit = Number(process.env.VITE_EVIDENCE_UPLOAD_MAX_MB)
  if (!Number.isInteger(uploadLimit) || uploadLimit < 1 || uploadLimit > 4) {
    throw new Error('Set VITE_EVIDENCE_UPLOAD_MAX_MB to an integer from 1 to 4 for Vercel deployments.')
  }
}

const devApiTarget = (process.env.VITE_DEV_API_PROXY || 'http://127.0.0.1:8000').trim().replace(/\/+$/, '')

function createBackendProxyConfig(target) {
  const proxyConfig = {
    target,
    changeOrigin: true,
    configure(proxy) {
      proxy.on('error', (_err, _req, res) => {
        if (res && !res.headersSent && typeof res.writeHead === 'function') {
          res.writeHead(502, { 'Content-Type': 'application/json' })
          res.end(JSON.stringify({
            detail: 'Registration and API backend is unreachable. Start the FacultyAdvance Django server and try again.',
            code: 'backend_unavailable',
          }))
        }
      })
    },
  }
  return {
    '/api': proxyConfig,
    '/django-admin': proxyConfig,
  }
}

const devProxy = createBackendProxyConfig(devApiTarget)

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: devProxy },
  preview: { proxy: devProxy },
  test: { environment: 'jsdom', setupFiles: './src/test-setup.js' },
})

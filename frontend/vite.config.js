import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

if (process.env.VERCEL === '1') {
  const rawApiUrl = (process.env.VITE_API_URL || '').trim()
  if (!rawApiUrl) {
    throw new Error('Set VITE_API_URL to the deployed Django API base URL before deploying the frontend.')
  }
  let parsedApiUrl
  try {
    parsedApiUrl = new URL(rawApiUrl)
  } catch {
    throw new Error('VITE_API_URL must be a valid HTTPS URL (for example, https://api.facultyadvance.example.edu/api/).')
  }
  if (parsedApiUrl.protocol !== 'https:' || parsedApiUrl.hostname === 'localhost' || parsedApiUrl.hostname === '127.0.0.1') {
    throw new Error('Production Vercel builds require an HTTPS non-localhost VITE_API_URL.')
  }
  const uploadLimit = Number(process.env.VITE_EVIDENCE_UPLOAD_MAX_MB)
  if (!Number.isInteger(uploadLimit) || uploadLimit < 1 || uploadLimit > 4) {
    throw new Error('Set VITE_EVIDENCE_UPLOAD_MAX_MB to an integer from 1 to 4 for Vercel deployments.')
  }
}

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

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const devApiTarget = (process.env.VITE_DEV_API_PROXY || env.VITE_DEV_API_PROXY || 'http://127.0.0.1:8000').trim().replace(/\/+$/, '')
  const devProxy = createBackendProxyConfig(devApiTarget)

  return {
    plugins: [react()],
    server: { port: 5173, proxy: devProxy },
    preview: { proxy: devProxy },
    test: { environment: 'jsdom', setupFiles: './src/test-setup.js' },
  }
})

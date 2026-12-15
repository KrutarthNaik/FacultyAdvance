import axios from 'axios'

export function resolveApiBaseUrl(
  rawUrl = import.meta.env.VITE_API_URL,
  isDev = import.meta.env.DEV,
) {
  const trimmed = String(rawUrl || '').trim()
  if (!trimmed) {
    return '/api/'
  }
  if (/^https?:\/\//i.test(trimmed)) {
    const parsed = new URL(trimmed)
    if (isDev && (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost')) {
      return '/api/'
    }
    if (!parsed.pathname || parsed.pathname === '/') {
      parsed.pathname = '/api/'
    } else if (!parsed.pathname.endsWith('/')) {
      parsed.pathname = `${parsed.pathname}/`
    }
    return parsed.toString()
  }
  return trimmed.endsWith('/') ? trimmed : `${trimmed}/`
}

const api = axios.create({
  baseURL: resolveApiBaseUrl(),
  timeout: 15000,
})
let activeRefreshPromise = null
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})
api.interceptors.response.use((response) => response, async (error) => {
  const original = error.config
  const requestUrl = String(original?.url || '')
  if (
    error.response?.status === 401
    && !original?._retry
    && !requestUrl.includes('auth/token/')
    && localStorage.getItem('refresh_token')
  ) {
    original._retry = true
    try {
      if (!activeRefreshPromise) {
        activeRefreshPromise = axios.post(
          `${api.defaults.baseURL}auth/token/refresh/`,
          { refresh: localStorage.getItem('refresh_token') },
          { timeout: 15000 },
        ).then((refreshed) => {
          localStorage.setItem('access_token', refreshed.data.access)
          if (refreshed.data.refresh) {
            localStorage.setItem('refresh_token', refreshed.data.refresh)
          }
          return refreshed.data.access
        }).finally(() => {
          activeRefreshPromise = null
        })
      }
      const nextAccess = await activeRefreshPromise
      original.headers = original.headers || {}
      original.headers.Authorization = `Bearer ${nextAccess}`
      return api(original)
    } catch {
      localStorage.removeItem('access_token')
      localStorage.removeItem('refresh_token')
      window.location.href = '/login'
    }
  }
  return Promise.reject(error)
})
export default api

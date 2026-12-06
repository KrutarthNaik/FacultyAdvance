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
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})
api.interceptors.response.use((response) => response, async (error) => {
  const original = error.config
  if (error.response?.status === 401 && !original?._retry && localStorage.getItem('refresh_token')) {
    original._retry = true
    try {
      const refreshed = await axios.post(`${api.defaults.baseURL}auth/token/refresh/`, { refresh: localStorage.getItem('refresh_token') })
      localStorage.setItem('access_token', refreshed.data.access)
      original.headers.Authorization = `Bearer ${refreshed.data.access}`
      return api(original)
    } catch {
      localStorage.clear()
      window.location.href = '/login'
    }
  }
  return Promise.reject(error)
})
export default api

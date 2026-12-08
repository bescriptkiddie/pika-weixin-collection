import { computed, shallowRef } from 'vue'

export const isHosted = import.meta.env.MODE === 'b612'
export interface SiteUser { username: string; role: 'member' | 'admin'; enabled: boolean }
export const viewer = shallowRef<SiteUser | null>(null)
export const isMember = computed(() => isHosted && viewer.value?.role === 'member')
export function memberPage(path: string) {
  return ['/collect/link', '/collect/channels', '/mcp', '/feed', '/settings', '/runs/monitor', '/account', '/stats', '/runs/logs'].includes(path)
}
export const sessionProblem = shallowRef('')
const nativeFetch = window.fetch.bind(window)
const sessionSignal = 'wxcollect-session-change'

export function safeReturnPath(value: unknown) {
  return typeof value === 'string' && /^\/(?!\/)/.test(value) && !value.startsWith('/login') ? value : '/settings'
}

export async function checkSession() {
  try {
    const response = await nativeFetch('/api/site/me', { cache: 'no-store' })
    if (response.status === 401 || response.status === 403) {
      viewer.value = null
      sessionProblem.value = ''
      return
    }
    if (!response.ok) throw new Error()
    const result = await response.json()
    const user: SiteUser = result.user ?? result
    if (!user.username || !user.enabled || !['admin', 'member'].includes(user.role)) throw new Error()
    viewer.value = user
    sessionProblem.value = ''
  } catch {
    viewer.value = null
    sessionProblem.value = '暂时无法连接采集服务，请稍后重试。'
  }
}

export async function siteRequest<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch('/api/site/' + path, {
    method,
    cache: 'no-store',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) {
    const result = await response.json().catch(() => ({}))
    const message = result.detail ?? result.error
    throw new Error(typeof message === 'string' ? message : '请求失败，请稍后重试。')
  }
  if (response.status === 204) return undefined as T
  return await response.json() as T
}

export function resumeAt(path: string) {
  window.location.replace(window.location.pathname + window.location.search + '#' + path)
  window.location.reload()
}

function clearSitePreferences() {
  for (const key of Object.keys(localStorage)) {
    if (key.startsWith('wxcollect:') || key === 'config' || key === 'wechat-reading') localStorage.removeItem(key)
  }
}

export function announceSessionChange() {
  try {
    clearSitePreferences()
    localStorage.setItem(sessionSignal, crypto.randomUUID())
  } catch { /* Storage may be disabled. */ }
}

export const readingStorage = {
  getItem(key: string) {
    return localStorage.getItem(isHosted ? 'wxcollect:' + viewer.value?.username + ':' + key : key)
  },
  setItem(key: string, value: string) {
    localStorage.setItem(isHosted ? 'wxcollect:' + viewer.value?.username + ':' + key : key, value)
  },
}

export function watchSession() {
  if (!isHosted) return
  window.addEventListener('storage', (event) => {
    if (event.key === sessionSignal) window.location.reload()
  })
  let checking: Promise<void> | undefined
  window.fetch = async (input, options) => {
    const response = await nativeFetch(input, options)
    if (response.status !== 401 || !viewer.value) return response
    const url = new URL(input instanceof Request ? input.url : input.toString(), window.location.href)
    if (url.origin !== location.origin || !/^\/(api|data)\//.test(url.pathname)) return response
    checking ??= checkSession().then(() => {
      if (!viewer.value && !sessionProblem.value) {
        clearSitePreferences()
        resumeAt('/login?next=' + encodeURIComponent(safeReturnPath(location.hash.slice(1))))
      }
    }).finally(() => { checking = undefined })
    await checking
    return response
  }
}

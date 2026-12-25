/**
 * Fusion authentication API client (standalone — no quotation module).
 *
 * Sessions are bearer tokens signed by the backend; the token is stored in
 * localStorage so every API call can present it. The server re-validates the
 * token and module permissions on every business call.
 */
import client from './client'

export type UserRole = 'admin' | 'sales'

export type AuthSession = {
  token: string
  username: string
  role: UserRole
  display_name: string | null
  must_change_password?: boolean
  modules?: string[]
  access_level?: 'write' | 'read'
}

export type AccessUser = {
  id: string
  username: string
  email: string | null
  display_name: string | null
  role: UserRole
  status: 'PENDING_VERIFICATION' | 'ACTIVE' | 'DISABLED'
  active: boolean
  created_at: string | null
  last_login_at: string | null
  disabled_at: string | null
  modules: string[]
  access_level: 'write' | 'read'
  must_change_password: boolean
}

export type AccessSession = AuthSession & {
  email: string | null
  status: AccessUser['status']
}

export const TOKEN_KEY = 'spf.auth.token'
export const SESSION_KEY = 'spf.auth.session'

export function loadSession(): AuthSession | null {
  try {
    const raw = localStorage.getItem(SESSION_KEY)
    return raw ? (JSON.parse(raw) as AuthSession) : null
  } catch {
    return null
  }
}

export function saveSession(session: AuthSession | null): void {
  if (session) {
    localStorage.setItem(SESSION_KEY, JSON.stringify(session))
    localStorage.setItem(TOKEN_KEY, session.token)
  } else {
    localStorage.removeItem(SESSION_KEY)
    localStorage.removeItem(TOKEN_KEY)
  }
}

export function authHeader(): Record<string, string> {
  const token = localStorage.getItem(TOKEN_KEY)
  return token ? { Authorization: `Bearer ${token}` } : {}
}

/** Module keys -> Chinese labels shown in the Fusion shell. */
export const MODULE_LABELS: Record<string, string> = {
  'simple-packing': '简易智能装箱',
  loading: '装柜方案设计',
  'loading-experiments': '实验策略',
  excel: 'Excel 货物导入',
  templates: '箱型模板',
  'customer-rules': '客户规则',
  history: '历史记录',
  accounts: '账号与权限',
}

export const MODULE_ORDER = [
  'simple-packing', 'loading', 'excel', 'customer-rules', 'templates',
  'loading-experiments', 'history', 'accounts',
]

/** First module in menu order that the account holds. */
export function primaryModuleLabel(modules: string[] | undefined): string {
  if (!modules?.length) return ''
  for (const key of MODULE_ORDER) {
    if (modules.includes(key)) return MODULE_LABELS[key] || key
  }
  return MODULE_LABELS[modules[0]] || modules[0]
}

/** Public hint used by the login page to render "登录<第一项权限>" before auth. */
export function fetchModuleHint(username: string): Promise<{ modules: string[] }> {
  return client.post<{ modules: string[] }>('/auth/module-hint', { username })
}

export function loginAccess(email: string, password: string): Promise<AccessSession> {
  return client.post<AccessSession>('/auth/login', { username: email, password })
}

export function fetchAccessMe(): Promise<AccessUser> {
  return client.get<AccessUser>('/auth/me', { headers: authHeader() })
}

export function logoutAccess(): Promise<{ logged_out: boolean }> {
  return client.post('/auth/logout', {}, { headers: authHeader() })
}

export function changeAccessPassword(body: {
  old_password: string
  new_password: string
  confirm_password: string
}): Promise<{ changed: boolean }> {
  return client.post('/auth/change-password', body, { headers: authHeader() })
}

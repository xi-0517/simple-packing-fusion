import axios from 'axios'
import type { AxiosInstance, AxiosRequestConfig } from 'axios'

/**
 * Error shape normalised from the backend's `{data, meta, error}` envelope.
 *
 * The backend always answers with that envelope, so a failed request carries a
 * machine-readable `code` that the UI can branch on (for example
 * `EXPORT_CONFIRMATION_REQUIRED` or `TEMPLATE_ANCHOR_BLOCKED`).
 */
export type ApiError = Error & {
  code?: string
  status?: number
  details?: unknown
  /**
   * The whole structured `error` object the backend returned.
   *
   * Gate 1R / N-4: business rejections carry context next to `code` (for
   * example `hard_error_codes`, `current_plan_hash`, `from_state`).  Only
   * `details` used to survive, so the UI could show a sentence but never say
   * *which* rule failed.  Keeping the raw object is purely additive.
   */
  payload?: Record<string, unknown>
}

type Envelope<T> = {
  data: T
  meta?: { request_id?: string | null; timestamp?: string }
  error: { code: string; message: string; details?: unknown } | null
}

const instance: AxiosInstance = axios.create({
  // Relative by default: the backend serves this bundle itself, so the API always lives on
  // whatever origin served the page. A hardcoded http://127.0.0.1:8000 meant the app only
  // worked on exactly that port -- on any other port (or host) every call failed with a
  // Network Error before it even reached the server. VITE_API_BASE_URL still overrides it.
  baseURL: import.meta.env.VITE_API_BASE_URL || '/api/v1',
  timeout: 60000,
})

function toApiError(message: string, code?: string, status?: number, details?: unknown,
                    payload?: Record<string, unknown>): ApiError {
  const error = new Error(message) as ApiError
  if (code !== undefined) error.code = code
  if (status !== undefined) error.status = status
  if (details !== undefined) error.details = details
  if (payload !== undefined) error.payload = payload
  return error
}

// Gate 5A: every API call carries the signed session when one exists. Reading
// the same key the quotation auth module writes avoids a circular import while
// guaranteeing that quote/history/PDF requests never fall back to anonymous.
instance.interceptors.request.use((config) => {
  const token = localStorage.getItem('spf.auth.token')
  if (token) {
    config.headers = config.headers || {}
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

instance.interceptors.response.use(
  (response) => {
    const body = response.data as Envelope<unknown> | undefined
    if (body && typeof body === 'object' && 'error' in body) {
      if (body.error) {
        throw toApiError(
          body.error.message || body.error.code || '请求失败',
          body.error.code,
          response.status,
          body.error.details,
          body.error as unknown as Record<string, unknown>,
        )
      }
      // Unwrap the envelope so callers work with the payload directly.
      response.data = body.data
      return response
    }
    return response
  },
  (error) => {
    const body = error?.response?.data
    const raw = body?.error?.message ?? body?.detail?.message ?? body?.detail ?? error?.message
    const message = typeof raw === 'string' ? raw : JSON.stringify(raw ?? '网络请求失败')
    // FastAPI's own handler puts the structured object on `detail`; the project
    // envelope puts it on `error`.  Both are preserved so callers can read
    // business context (hard_error_codes, current_plan_hash, ...) by code.
    const structured = (body?.error && typeof body.error === 'object')
      ? body.error
      : (body?.detail && typeof body.detail === 'object' ? body.detail : undefined)
    return Promise.reject(
      toApiError(
        message,
        body?.error?.code ?? body?.detail?.code,
        error?.response?.status,
        body?.error?.details ?? body?.detail?.details,
        structured as Record<string, unknown> | undefined,
      ),
    )
  },
)

/** Typed HTTP helpers that resolve to the unwrapped `data` payload. */
const client = {
  async get<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
    const response = await instance.get<T>(url, config)
    return response.data
  },
  async post<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
    const response = await instance.post<T>(url, data, config)
    return response.data
  },
  async patch<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
    const response = await instance.patch<T>(url, data, config)
    return response.data
  },
  async put<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
    const response = await instance.put<T>(url, data, config)
    return response.data
  },
  async delete<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
    const response = await instance.delete<T>(url, config)
    return response.data
  },
  /** Upload one file with progress reporting.
   *
   * A dedicated helper (rather than a raw config at each call site) keeps the
   * progress callback typed and lets the caller abort a single upload without
   * touching the shared client defaults. `total` can be absent when the browser
   * cannot compute it, in which case 0 is reported rather than a made-up value.
   */
  async upload<T>(
    url: string,
    file: File | null,
    options?: {
      onProgress?: (percent: number) => void
      signal?: AbortSignal
      fields?: Record<string, string | string[]>
    },
  ): Promise<T> {
    const formData = new FormData()
    // A null file is the "reference an already-stored file" case: the caller
    // sends a file_id field instead, and an empty `file` part would make the
    // endpoint see a zero-byte upload.
    if (file) formData.append('file', file)
    for (const [key, value] of Object.entries(options?.fields ?? {})) {
      // A repeated field (e.g. container_codes=20GP&container_codes=20GP) is how
      // FastAPI receives a list; sending one comma-joined string would arrive as
      // a single box type.
      if (Array.isArray(value)) value.forEach((item) => formData.append(key, item))
      else formData.append(key, value)
    }
    const response = await instance.post<T>(url, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      signal: options?.signal,
      onUploadProgress: (event) => {
        if (!options?.onProgress) return
        const total = event.total ?? 0
        options.onProgress(total > 0 ? Math.min(100, Math.round((event.loaded / total) * 100)) : 0)
      },
    })
    return response.data
  },
  /** POST and receive a file, with the error envelope still readable.
   *
   * `responseType: 'blob'` makes the failure path useless on its own: a 422
   * arrives as a Blob, the interceptor's `'error' in body` check sees an
   * opaque object, and the caller is left with "Request failed with status code
   * 422" -- which is exactly the message a failed PDF self-check must *not*
   * produce, because the check's reason ("prints on 2 pages", "0.00 where a
   * charge belongs") is the actionable part.  So the blob is re-read as text
   * and the envelope is parsed here.
   */
  async blob(
    url: string,
    data?: unknown,
    config?: AxiosRequestConfig,
  ): Promise<{ blob: Blob; filename: string | null }> {
    try {
      const response = await instance.post<Blob>(url, data, { ...config, responseType: 'blob' })
      const disposition = String(response.headers['content-disposition'] ?? '')
      const match = /filename\*=UTF-8''([^;]+)/i.exec(disposition) ?? /filename="?([^";]+)"?/i.exec(disposition)
      let filename: string | null = null
      if (match) {
        try {
          filename = decodeURIComponent(match[1])
        } catch {
          filename = match[1]
        }
      }
      return { blob: response.data as unknown as Blob, filename }
    } catch (error) {
      const response = (error as { response?: { data?: unknown; status?: number } }).response
      const payload = response?.data
      if (payload instanceof Blob) {
        const text = await payload.text()
        type EnvelopeError = { error?: { code?: string; message?: string; details?: unknown } }
        let parsed: EnvelopeError | null = null
        try {
          parsed = JSON.parse(text) as EnvelopeError
        } catch {
          parsed = null
        }
        if (parsed?.error) {
          throw toApiError(
            parsed.error.message || parsed.error.code || '导出失败',
            parsed.error.code,
            response?.status,
            parsed.error.details,
          )
        }
        throw toApiError(text || '导出失败', 'FILE_REQUEST_FAILED', response?.status)
      }
      throw error
    }
  },
  /**
   * Download a file through the authenticated axios instance.
   *
   * Plain <a href> / window.location downloads bypass the request interceptor,
   * so under STRICT_MODULE_ACCESS=1 they would get a 401. Fetching the blob here
   * keeps the Bearer token on the request, then a temporary object URL triggers
   * a real browser save with no token ever in the address bar.
   */
  async download(url: string, filename: string): Promise<void> {
    const response = await instance.get<Blob>(url, { responseType: 'blob' })
    const objectUrl = URL.createObjectURL(new Blob([response.data]))
    const anchor = document.createElement('a')
    anchor.href = objectUrl
    anchor.download = filename
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
  },
  /**
   * Absolute URL for an API path, used for downloads and "open in a tab".
   *
   * Callers pass either a path relative to the API root (`/loading/plans/…`) or
   * one that already spells the prefix out (`/api/v1/jinzhou/…`).  Both must work:
   * `new URL('/loading/…', 'http://host/api/v1')` drops the prefix and produced a
   * 404 on every export link that used the short form.
   */
  absoluteUrl(path: string): string {
    const base = (instance.defaults.baseURL ?? '/api/v1').replace(/\/+$/, '')
    const trimmed = path.startsWith('/') ? path : `/${path}`
    const alreadyPrefixed = trimmed === base || trimmed.startsWith(`${base}/`)
    const suffix = alreadyPrefixed ? trimmed.slice(base.length) : trimmed
    const absoluteBase = /^https?:\/\//i.test(base)
      ? base
      : new URL(base, window.location.origin).toString().replace(/\/+$/, '')
    return `${absoluteBase}${suffix}`
  },
}

/**
 * Human-readable description of a business rejection.
 *
 * The backend raises structured errors (`{code, message, ...context}`).  Showing
 * `err.message` alone hides *which* rule failed: a rejected placement says
 * "服务端独立校验未通过" while the actual cause sits in `hard_error_codes`.
 * This joins the business code with the sentence and the concrete rule codes so
 * the operator can act on it.  Unknown/network errors fall back to the message.
 */
/**
 * UI V3.2 P1-02：真实错误码 → 货代可理解的三段式（发生了什么 / 为什么 / 下一步）。
 * 只改展示文案，不改 ApiError.code/payload 与后端真实状态；未知码原样透出，
 * 原始码始终保留在方括号里供高级诊断，绝不吞错误、不把未知翻译成成功。
 */
const ERROR_GUIDANCE: Record<string, { what: string; why: string; next: string }> = {
  OVERLAP: { what: '货物与已有货物发生空间重叠', why: '该位置的占用空间已被占用', next: '调整位置或抬高货物后重新检查' },
  FLOATING_PACKAGE: { what: '货物悬空、下方没有支撑', why: '箱底没有落在柜底或已有货物顶面', next: '用重力落位或降低高度，让它落在支撑面上' },
  SUPPORT_MISSING: { what: '货物支撑不足', why: '底面没有被下方货物充分托住', next: '移动到支撑更充分的位置，或降低高度' },
  PAYLOAD_EXCEEDED: { what: '超过柜体/货物承重上限', why: '该叠放超出允许重量', next: '换柜、减重或改为不叠放' },
  DOOR_WIDTH_EXCEEDED: { what: '货物超出柜门宽度', why: '该尺寸无法从柜门进入', next: '调整朝向或换用更宽的柜型' },
  CONFIRM_REVALIDATION_FAILED: { what: '落位未通过最终校验', why: '服务端复核发现该位姿不合规', next: '按提示调整后重新确认，或取消放置重新摆放' },
  VALIDATION_FAILED: { what: '方案校验未通过', why: '存在不满足规则的位置', next: '查看校验中心的逐条问题并修正' },
  EXPORT_CONFIRMATION_REQUIRED: { what: '导出前需要先确认方案', why: '当前方案尚未冻结/确认', next: '先完成权威校验与方案确认，再导出' },
  TEMPLATE_ANCHOR_BLOCKED: { what: '客户模板锚点受限', why: '原始模板的单据锚点不允许覆盖', next: '使用新模板或联系管理员处理锚点' },
  FILE_REQUEST_FAILED: { what: '文件下载失败', why: '服务端未能生成或返回文件', next: '稍后重试；若持续失败请检查方案状态' },
}

/** 三段式文案；未收录的码返回 null，由调用方保留原始 message。 */
export function describeErrorGuidance(code: string): string | null {
  const g = ERROR_GUIDANCE[code]
  if (!g) return null
  return `${g.what}。原因：${g.why}。建议：${g.next}。`
}

export function describeApiError(err: unknown): string {
  const e = err as ApiError
  const code = typeof e?.code === 'string' ? e.code : ''
  const message = typeof e?.message === 'string' ? e.message : String(err ?? '')
  const payload = (e?.payload ?? {}) as Record<string, unknown>
  const ruleCodes: string[] = []
  for (const key of ['hard_error_codes', 'customer_error_codes', 'evidence_codes']) {
    const value = payload[key]
    if (Array.isArray(value)) {
      for (const item of value) {
        const text = String(item)
        if (text) ruleCodes.push(text)
      }
    }
  }
  const guidance = describeErrorGuidance(code)
  const parts: string[] = []
  if (guidance) parts.push(guidance)
  if (message) parts.push(guidance ? `（原信息：${message}）` : message)
  // 原始码始终保留，供高级诊断追溯；不再用裸 [code] 当主文案。
  if (code) parts.push(`[${code}]`)
  if (ruleCodes.length) parts.push(`规则：${Array.from(new Set(ruleCodes)).join(', ')}`)
  return parts.join(' ') || '操作失败'
}

export default client

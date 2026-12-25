/**
 * 满载寻优 PDF 的请求体组装（纯函数，无 IO、无依赖）。
 *
 * 单独拆出来的唯一原因：这里有一条**不该被随手改掉**的口径差异。
 *
 * 后端把 `images` 的三种形态当成三件事：
 *   · 字段不存在  → 老调用方，报告不加页（保持原格式）；
 *   · `{}`        → 要放图但一张也没截到，报告印一页缺图说明；
 *   · 非空        → 印「三维实景」页。
 *
 * 如果这里为了"统一"总是写 `images: {}`，所有不带截图的老调用（脚本、E2E、
 * 二次开发的接口用户）报告会凭空多一页"本页没有实景图"，而这页对他们毫无意义。
 * 反过来，如果省掉 `{}`，浏览器端 WebGL 失败时报告会静默少一页，读报告的人
 * 会把"没截到"当成"这柜没有实景图"。
 */

import { sanitizeReportName } from './reportNaming.ts'

export type FullLoadCaptures = {
  /** 视角名 → dataURL（可空对象：说明要放图但没截到）。 */
  images: Record<string, string>
  /** 被截图的柜位（0 基）。 */
  slot: number
}

export type FullLoadPdfBody = {
  result: unknown
  file_name: string | null
  images?: Record<string, string>
  slot?: number
  /** 用户自填的报告名。只有真的填了才出现——老调用方的请求体一个字节都不变。 */
  report_name?: string
}

export function buildFullLoadPdfBody(
  result: unknown,
  fileName?: string | null,
  captures?: FullLoadCaptures | null,
  reportName?: string | null,
): FullLoadPdfBody {
  const body: FullLoadPdfBody = { result, file_name: fileName ?? null }
  if (captures) {
    body.images = captures.images
    body.slot = captures.slot
  }
  const named = sanitizeReportName(reportName)
  if (named) body.report_name = named
  return body
}

/**
 * 工程报告（客户展示版 / 内部工程版）的请求体。
 *
 * 与满载寻优同一个三态口径，只是形状不同：工程报告是**多柜**的，所以图按
 * 柜位分组（`{ "0": {iso, top, ...}, "1": {...} }`），而不是单柜的扁平四视角。
 *   · 不传 `scenes`   → 报告与以前完全一致，不出实景节；
 *   · 传 `{}`         → 明确"这次没截到图"，报告印一段说明；
 *   · 传非空          → 有图的柜位各出一页实景。
 * 页面上一张柜位图都没打开过时 `captures` 就是 `{}`，正是第二种，不能省。
 */
export type EngineeringPdfBody = {
  frozen: Record<string, unknown>
  file_name: string | null
  scenes?: Record<string, Record<string, string>>
  report_name?: string
}

export function buildEngineeringPdfBody(
  frozen: Record<string, unknown>,
  fileName?: string | null,
  scenes?: Record<string, Record<string, string>> | null,
  reportName?: string | null,
): EngineeringPdfBody {
  const body: EngineeringPdfBody = { frozen, file_name: fileName ?? null }
  // `null` 与"不传"同义（老调用方）；只有真的给了对象才写进请求体。
  if (scenes) body.scenes = scenes
  const named = sanitizeReportName(reportName)
  if (named) body.report_name = named
  return body
}

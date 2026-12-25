/**
 * 三维物理操控实验室 · 实验快照导出（纯函数 + 一个下载壳）
 *
 * 为什么必须有这个文件：实验室会话只活在 React 内存里，既没有写库也没有
 * localStorage。关掉标签页，用户手工装满的那一柜就永久消失。在补上持久化
 * 之前，**导出 JSON 是唯一能抢救人工成果的通道**，因此这里刻意不依赖任何
 * 服务端接口，也不碰正式 Plan。
 *
 * 三条口径：
 *   1. 只导出真实 XYZ。标签的屏幕坐标是渲染产物，不能当货物位置。
 *   2. 明确标注 kind = LAB_EXPERIMENT，任何下游都不得把它误当正式方案。
 *   3. 自带支撑关系与业务结论快照，使这份文件离开系统后仍可复核。
 */

import { supportOf } from './labGravity.ts'
import type { LabInterior } from './labMath.ts'
import type { LabSession } from './labSession.ts'
import type { LabBusinessVerdict } from './labBusiness.ts'

/** 结构版本：将来加字段时靠它判断兼容性。 */
export const LAB_EXPORT_SCHEMA = 'lab-snapshot/1'

export type LabExportPlacement = {
  package_id: string
  name: string | null
  x_mm: number
  y_mm: number
  z_mm: number
  length_mm: number
  width_mm: number
  height_mm: number
  rotated: boolean
  /**
   * 已确认毛重（仅当来源声明为 gross/line_total_gross 时有值）。
   * 净重、未标注、估算一律 null —— 报告显示「—」，不得冒充 G.W.。
   */
  gross_weight_kg: number | null
  /** 规划配重质量（毛重优先，否则净重；用于重心/配载，不等于毛重）。 */
  planning_mass_kg: number | null
  /** 重量口径（weight_semantics 类）。 */
  weight_semantics: string
  /** 体积 m³（按占位尺寸，即已旋转后的长宽）。 */
  volume_m3: number
  /** 下方实际接触的货物 id（几何接触，不含业务判定）。 */
  support_ids: string[]
  support_ratio: number
  on_floor: boolean
  /** 落地时本地算出的结论，仅供复核，不是正式 Validator 裁决。 */
  landing_status: string | null
}

export type LabExportPayload = {
  schema: string
  kind: 'LAB_EXPERIMENT'
  exported_at: string
  /** 给任何拿到这份文件的人看的免责声明。 */
  warning: string
  plan: {
    plan_id: string
    plan_hash: string
    slot: number
    container_code: string
    interior: { length_mm: number; width_mm: number; height_mm: number }
  }
  summary: {
    placed_count: number
    pool_count: number
    /** 柜外暂存件数：单独一项，**不计入** placed_count / volume_utilization。 */
    staged_count: number
    package_count: number
    placed_volume_m3: number
    interior_volume_m3: number
    volume_utilization: number
    /**
     * 柜内货物规划质量合计（kg）。
     *
     * 在这里算而不是让报告层再算一遍：PDF 只应**呈现**快照，不应该对同一份
     * 数据有第二套算法。两处各算一次，迟早会有一处忘了跳过 null，导出的
     * 重量就和屏幕上的对不上，而报告是要签字归档的。
     */
    placed_mass_kg: number
    /** 质量未声明的件数：合计里不含它们，必须让读报告的人看见这个缺口。 */
    mass_unknown_count: number
    /** 其中来源明确声明毛重的件数；< mass_unknown 的补集说明"有配重质量但不是 G.W."。 */
    verified_gross_count: number
    /** 快照栈深度：说明这份布局是经过多少步操作形成的。 */
    history_steps: number
    history_labels: string[]
  }
  placements: LabExportPlacement[]
  /**
   * 柜外操作暂存区的货物。
   *
   * 单独成段而不是并进 placements：它们的 sx/sy 是**暂存局部坐标**，不是柜内
   * XYZ。混进 placements 会让任何读这份文件的人（包括将来的自己）把暂存位置
   * 当成真实装载位置，进而算出错误的利用率。
   */
  staged: Array<{
    package_id: string
    name: string
    /** 暂存局部坐标（原点 = 暂存区左下角）。 */
    staging_sx_mm: number
    staging_sy_mm: number
    /** 暂存区叠层高度：0 表示放在台面上，>0 表示摞在别的暂存货上。 */
    staging_sz_mm: number
    length_mm: number
    width_mm: number
    height_mm: number
    /** null = 来源未声明毛重或口径非 G.W.；报告显示「—」。 */
    gross_weight_kg: number | null
    planning_mass_kg: number | null
    weight_semantics: string
  }>
  pool: Array<{
    package_id: string
    name: string
    length_mm: number
    width_mm: number
    height_mm: number
    /** null = 来源未声明毛重或口径非 G.W.。 */
    gross_weight_kg: number | null
    planning_mass_kg: number | null
    weight_semantics: string
  }>
  /** 每件货在会话里的状态（LAB_PLACED / AVAILABLE / RETURNED …）。 */
  states: Record<string, string>
  /** 进入实验那一刻的基线件数，用于区分"原方案已有"与"人工新装入"。 */
  baseline_ids: string[]
  business: null | {
    status: string
    severity: string | null
    reason: string
    message: string
    placed_count: number
    plan_hash?: string
    plan_revision?: number
    hard_error_codes: string[]
    customer_error_codes: string[]
    warning_codes: string[]
    min_support_ratio?: number
  }
}

export type LabExportInput = {
  planId: string
  planHash: string
  slot: number
  interior: LabInterior & { code?: string }
  session: LabSession
  business?: LabBusinessVerdict | null
  /** 注入时间，便于测试固定输出。 */
  now?: Date
}

function round(value: number, digits = 1): number {
  const f = 10 ** digits
  return Math.round(value * f) / f
}

function volumeM3(l: number, w: number, h: number): number {
  return (l * w * h) / 1_000_000_000
}

/**
 * 会话里的质量 → 导出质量。
 *
 * `LabPlacement.mass_kg` 是必填 number，缺省会被 `num()` 折成 **0**。直接
 * 原样导出，报告上就会印出 `0.00 kg`——读的人会以为这件货真的没重量，而不是
 * "来源没声明"。所以 0 一律导出成 `null`，由报告显示 `—` 并计入
 * `mass_unknown_count`。
 *
 * 业务上 0 与未声明等价：一份没有重量的货物不能参与重心与配载判断。
 */
function exportMass(massKg: number | null | undefined): number | null {
  if (massKg == null) return null
  return massKg > 0 ? round(massKg, 2) : null
}

/** 与后端 weight_semantics.VERIFIED_GROSS 对齐：只有这两类才是来源声明的毛重。 */
const VERIFIED_GROSS = new Set(['gross', 'line_total_gross'])

function weightClass(semantics: string | null | undefined): string {
  return String(semantics || 'package_total_unlabelled')
}

/** 毛重字段：仅已确认毛重有值，净重/未标注/估算一律 null。 */
function exportGross(massKg: number | null | undefined, semantics: string | null | undefined): number | null {
  return VERIFIED_GROSS.has(weightClass(semantics)) ? exportMass(massKg) : null
}

/**
 * 把一次实验会话压成可归档的 JSON。
 *
 * 支撑率在这里重算一遍而不是抄 `landing`：`landing` 是落位那一刻的结论，
 * 后续可能有别的货被抽走或落下，它已经过期。以当前 XYZ 重算才是这份文件
 * 描述的那份布局的真实支撑关系。
 */
export function buildLabExport(input: LabExportInput): LabExportPayload {
  const { session, interior } = input
  const boxes = session.placements.map((p) => ({
    id: p.id, x: p.x, y: p.y, z: p.z,
    length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm,
  }))

  const placements: LabExportPlacement[] = session.placements.map((p, i) => {
    const others = boxes.filter((_, j) => j !== i)
    const support = supportOf(boxes[i], others)
    return {
      package_id: p.id,
      name: p.name ?? null,
      x_mm: round(p.x), y_mm: round(p.y), z_mm: round(p.z),
      length_mm: round(p.length_mm), width_mm: round(p.width_mm), height_mm: round(p.height_mm),
      rotated: Boolean(p.rotated),
      gross_weight_kg: exportGross(p.mass_kg, p.weight_semantics),
      planning_mass_kg: exportMass(p.mass_kg),
      weight_semantics: weightClass(p.weight_semantics),
      volume_m3: round(volumeM3(p.length_mm, p.width_mm, p.height_mm), 4),
      support_ids: support.ids,
      support_ratio: round(support.ratio, 4),
      on_floor: support.onFloor,
      landing_status: p.landing?.status ?? null,
    }
  })

  const placedVolume = placements.reduce((sum, p) => sum + p.volume_m3, 0)
  const interiorVolume = volumeM3(interior.length_mm, interior.width_mm, interior.height_mm)
  // 配载/重心用规划质量（毛重优先，否则净重），不是"已确认毛重"字段。
  // 把汇总口径从 gross 改为 planning_mass，避免净重货物被算成 0 kg。
  const knownMass = placements.filter((p) => p.planning_mass_kg != null)
  const placedMass = knownMass.reduce((sum, p) => sum + (p.planning_mass_kg ?? 0), 0)
  const verifiedGrossCount = placements.filter((p) => p.gross_weight_kg != null).length

  return {
    schema: LAB_EXPORT_SCHEMA,
    kind: 'LAB_EXPERIMENT',
    exported_at: (input.now ?? new Date()).toISOString(),
    warning:
      '这是三维物理实验室的实验会话快照，不是正式装柜方案。不得据此出运，'
      + '也不得覆盖正式 Plan。业务合规性以服务端生产 Validator 的返回为准。',
    plan: {
      plan_id: input.planId,
      plan_hash: input.planHash,
      slot: input.slot,
      container_code: input.interior.code ?? session.code,
      interior: {
        length_mm: round(interior.length_mm),
        width_mm: round(interior.width_mm),
        height_mm: round(interior.height_mm),
      },
    },
    summary: {
      placed_count: placements.length,
      pool_count: session.pool.length,
      staged_count: (session.staged ?? []).length,
      package_count: placements.length + (session.staged ?? []).length + session.pool.length,
      placed_volume_m3: round(placedVolume, 4),
      interior_volume_m3: round(interiorVolume, 4),
      volume_utilization: interiorVolume > 0 ? round(placedVolume / interiorVolume, 4) : 0,
      placed_mass_kg: round(placedMass, 2),
      mass_unknown_count: placements.length - knownMass.length,
      verified_gross_count: verifiedGrossCount,
      history_steps: session.history.length,
      history_labels: session.history.map((h) => h.label),
    },
    placements,
    staged: (session.staged ?? []).map((s) => ({
      package_id: s.id,
      name: s.name,
      staging_sx_mm: round(s.sx),
      staging_sy_mm: round(s.sy),
      staging_sz_mm: round(s.sz ?? 0),
      length_mm: round(s.length_mm),
      width_mm: round(s.width_mm),
      height_mm: round(s.height_mm),
      gross_weight_kg: exportGross(s.mass_kg, s.weight_semantics),
      planning_mass_kg: exportMass(s.mass_kg),
      weight_semantics: weightClass(s.weight_semantics),
    })),
    pool: session.pool.map((c) => ({
      package_id: c.id,
      name: c.name,
      length_mm: round(c.length_mm),
      width_mm: round(c.width_mm),
      height_mm: round(c.height_mm),
      gross_weight_kg: exportGross(c.mass_kg, c.weight_semantics),
      planning_mass_kg: exportMass(c.mass_kg),
      weight_semantics: weightClass(c.weight_semantics),
    })),
    states: { ...session.states },
    baseline_ids: session.baseline.map((p) => p.id),
    business: input.business
      ? {
        status: input.business.status,
        severity: input.business.severity,
        reason: input.business.reason,
        message: input.business.message,
        placed_count: input.business.placed_count,
        plan_hash: input.business.plan_hash,
        plan_revision: input.business.plan_revision,
        hard_error_codes: [...input.business.hard_error_codes],
        customer_error_codes: [...input.business.customer_error_codes],
        warning_codes: [...input.business.warning_codes],
        min_support_ratio: input.business.support?.min_support_ratio,
      }
      : null,
  }
}

/** 建议文件名：带柜型、件数与时间，方便在文件夹里区分多次实验。 */
export function labExportFilename(payload: LabExportPayload): string {
  const stamp = payload.exported_at.replace(/[-:]/g, '').replace(/\..*$/, '').replace('T', '-')
  const code = payload.plan.container_code || 'LAB'
  return `lab-${code}-${payload.summary.placed_count}pcs-${stamp}.json`
}

/**
 * 实验室 PDF 报告的请求体。
 *
 * `images` 是**浏览器实时渲染的 PNG dataURL**，键为视角名。它是可选段：
 * WebGL 截图失败（离屏上下文丢失、无 GPU 的无头环境）时只送 snapshot，
 * 后端会生成一份"有表格、无实景图"的报告，而不是整份导出失败。报告里会
 * 明确写"本页缺少实景图"，不会用一张重绘图冒充现场画面。
 */
export type LabPdfRequest = {
  name: string
  snapshot: LabExportPayload
  images: Record<string, string>
}

/** PDF 建议文件名：与 JSON 同源，但扩展名与用途不同，避免混放。 */
export function labPdfFilename(payload: LabExportPayload): string {
  const stamp = payload.exported_at.replace(/[-:]/g, '').replace(/\..*$/, '').replace('T', '-')
  const code = payload.plan.container_code || 'LAB'
  return `lab-${code}-${payload.summary.placed_count}pcs-${stamp}-装箱报告.pdf`
}

/** 通用下载壳：Blob → 浏览器保存。 */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.style.display = 'none'
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  // 立刻 revoke 会让部分浏览器取消下载，推迟一拍。
  setTimeout(() => URL.revokeObjectURL(url), 2000)
}

/** 浏览器下载壳。纯逻辑在 buildLabExport 里，这里只负责触发保存。 */
export function downloadLabExport(payload: LabExportPayload): string {
  const text = JSON.stringify(payload, null, 2)
  const name = labExportFilename(payload)
  const blob = new Blob([text], { type: 'application/json;charset=utf-8' })
  downloadBlob(blob, name)
  return name
}

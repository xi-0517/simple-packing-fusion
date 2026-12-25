/**
 * 实验室 · 货物清单来源（纯函数）
 *
 * 实验室此前直接把**页面当前的解析结果**当货物清单。解析结果与正式方案不是
 * 同一份东西：换一份 Excel、或者重新解析（`package_id` 会重新编号），页面上的
 * `parsed.packages` 就与 Plan 快照里的 `cargo_packages` 完全不同。
 *
 * 后果不是"少几件"，而是**整份实验结论失效**：服务端业务校验按 Plan 的货物
 * 清单核对 `cargo_id`，对不上直接 422 `LAB_CARGO_NOT_IN_PLAN`，实验室只能显示
 * `BUSINESS_UNKNOWN`。用户看到的是"我明明装满了 25 件，结论却是未知"。
 *
 * 实测样本（2026-12-07 用户快照 `lab-20GP-25pcs-20261207-074554.json`）：
 *   · Plan 来自 `新白.xlsx`，货物 `XY-7…XY-25` + `DLLS-1…11`，30 件；
 *   · 页面解析的是 `绿.xlsx`，货物 `ZY-7…ZY-32`，26 件；
 *   · 实验里 25 件**全部**不在 Plan 清单内，两边 id 集合零交集。
 * 面板左栏读的是 `plan.summary.unplaced_packages`（Plan 真值），实验室读的是
 * 页面解析结果——同一个界面上两栏本来就不是同一份清单。
 *
 * 所以清单只认一个来源：**Plan 快照自己的 `cargo_packages`**。只有当快照根本
 * 没有这份清单（老版本方案）时才退回页面解析结果，并且必须把"这份清单不属于
 * 该方案"明写在实验室顶部——不能让用户以为自己在给这个方案装柜。
 */

export type LabCargoSourceInput = {
  /** Plan 快照的 `cargo_packages`：方案的权威货物清单。 */
  planPackages?: Array<Record<string, unknown>> | null
  /** 页面当前的解析结果（`parsed.packages`）。 */
  parsePackages?: Array<Record<string, unknown>> | null
  /** 页面当前解析的文件名，只用于提示文案。 */
  parseLabel?: string | null
}

export type LabCargoSource = {
  /** 实际交给实验室的货物清单。 */
  packages: Array<Record<string, unknown>>
  /** 清单来源：`plan` = 方案快照自带；`parse` = 页面解析结果（仅老方案兜底）。 */
  from: 'plan' | 'parse'
  plan_count: number
  parse_count: number
  /** 两边 id 集合是否完全相同（顺序无关、无重复）。 */
  same_ids: boolean
  /** 需要在实验室顶部明写的提醒；null = 同源，无需提醒。 */
  note: string | null
}

/**
 * 「用当前箱单新建方案」的前置条件；`null` = 可以执行。
 *
 * 换箱单后池子不跟着变，是因为池子只认方案快照——要让实验对象真的换成新箱单，
 * 只能新建一份方案。新建方案的硬条件是**页面还得有那份解析会话**：服务端不接受
 * 前端兜里的一份货物清单，方案里的每一件都要能回指到某次解析（`parse_session_id`）。
 * 所以这里宁可把按钮换成一句原因，也不让用户点下去才吃到报错。
 */
export function labRebuildBlocker(input: {
  /** 页面当前的解析会话 id（`SimplePacking` 传下来的那一份）。 */
  parseSessionId?: string | null
  /** 页面当前解析出的可用货物件数（`resolveLabCargoSource().parse_count`）。 */
  parseCount: number
}): string | null {
  if (!input.parseSessionId) {
    return '页面没有解析会话，无法按当前箱单新建方案；请先在「A · 基础装箱」上传并完成解析。'
  }
  if (!(input.parseCount > 0)) {
    return '页面当前的解析结果是 0 件可用货物，新建出来只会是一份空方案。'
  }
  return null
}

function idOf(row: Record<string, unknown> | null | undefined): string {
  return String(row?.package_id ?? row?.cargo_id ?? '')
}

/** 去掉没有 id 的行：没有 id 的货进不了实验，也没法和 Plan 对上。 */
function usable(rows: Array<Record<string, unknown>> | null | undefined) {
  return (rows ?? []).filter((row) => idOf(row))
}

export function resolveLabCargoSource(input: LabCargoSourceInput): LabCargoSource {
  const planRows = usable(input.planPackages)
  const parseRows = usable(input.parsePackages)
  const planIds = planRows.map(idOf)
  const parseIds = parseRows.map(idOf)
  const planSet = new Set(planIds)
  const parseSet = new Set(parseIds)
  // 顺序无关；任一方向有重复 id 也算不同源（同一件货不能出现两次）。
  const sameIds = planIds.length === parseIds.length
    && planIds.length === planSet.size
    && planIds.every((id) => parseSet.has(id))

  if (planRows.length) {
    const note = sameIds ? null : [
      `本次实验的货物清单取自正式方案（${planRows.length} 件）。`,
      parseRows.length
        ? `页面当前解析的是${input.parseLabel ? `「${input.parseLabel}」` : '另一份箱单'}（${parseRows.length} 件），与方案不是同一份清单。`
        : '页面当前没有解析结果，与方案不是同一份清单。',
      '实验室只接受方案内的货物；放进来的货若不在方案清单里，服务端业务校验只能给出「未知」。',
    ].join('')
    return {
      packages: planRows, from: 'plan',
      plan_count: planRows.length, parse_count: parseRows.length,
      same_ids: sameIds, note,
    }
  }

  const note = parseRows.length ? [
    `该方案快照没有货物清单（老版本方案），实验室暂用页面当前解析结果（${parseRows.length} 件）。`,
    '这些货物不属于该方案，服务端业务校验会报「不在该 Plan 的货物清单里」，结论只能是未知。',
  ].join('') : null

  return {
    packages: parseRows, from: 'parse',
    plan_count: 0, parse_count: parseRows.length,
    same_ids: sameIds, note,
  }
}

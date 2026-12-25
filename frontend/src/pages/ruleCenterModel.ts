/**
 * V4.4 rule centre pure model helpers (unit-tested without a DOM).
 *
 * 规则条件组在前端是 {logic, children} 树；后端 normalize_condition 会转成
 * {all/any/not}。这里只处理编辑树与展示状态，不宣称任何规则“已生效”。
 */
export type Leaf = { field: string; op: string; value?: unknown }
export type Group = { logic: 'AND' | 'OR'; children: ConditionNode[] }
export type ConditionNode = Leaf | Group
export type Condition = ConditionNode | null

export function isGroup(node: ConditionNode): node is Group {
  return Boolean(node) && typeof node === 'object'
    && 'logic' in (node as Record<string, unknown>)
    && Array.isArray((node as Group).children)
}

export function emptyGroup(logic: 'AND' | 'OR' = 'AND'): Group {
  return { logic, children: [] }
}

export function newLeaf(field = 'package_type', op = 'equals', value = ''): Leaf {
  return { field, op, value }
}

/** 给条件树追加一个子节点，返回新树（不修改入参）。 */
export function addChild(node: Group, child: ConditionNode): Group {
  return { ...node, children: [...node.children, child] }
}

/** 按路径（子节点下标数组）替换/删除；路径为空时作用于根。 */
export function updateAtPath(
  root: Condition, path: number[], updater: (node: Condition) => Condition,
): Condition {
  if (path.length === 0) return updater(root)
  if (!root || !isGroup(root)) return root
  const [head, ...rest] = path
  if (head < 0 || head >= root.children.length) return root
  const nextChildren = root.children.map((child, i) => {
    if (i !== head) return child
    if (rest.length === 0) {
      const replaced = updater(child)
      return replaced
    }
    if (!isGroup(child)) return child
    return updateAtPath(child, rest, updater) ?? child
  }).filter((x): x is ConditionNode => Boolean(x))
  return { ...root, children: nextChildren }
}

export function removeAtPath(root: Condition, path: number[]): Condition {
  if (path.length === 0) return null
  if (!root || !isGroup(root)) return root
  const [head, ...rest] = path
  if (head < 0 || head >= root.children.length) return root
  if (rest.length === 0) {
    return { ...root, children: root.children.filter((_, i) => i !== head) }
  }
  return {
    ...root,
    children: root.children.map((child, i) => (
      i === head && isGroup(child) ? (removeAtPath(child, rest) as ConditionNode) : child
    )),
  }
}

/** 条件树转成人类可读摘要（列表/测试页展示用，不参与求值）。 */
export function describeCondition(node: Condition, fields: Record<string, string> = {},
  operators: Record<string, string> = {}): string {
  if (!node) return '无条件'
  if (!isGroup(node)) {
    const f = fields[node.field] ?? node.field
    const op = operators[node.op] ?? node.op
    const v = node.value === undefined || node.value === null || node.value === ''
      ? '' : ` ${String(node.value)}`
    return `${f} ${op}${v}`.trim()
  }
  const joiner = node.logic === 'AND' ? ' 且 ' : ' 或 '
  if (!node.children.length) return '（空条件组）'
  return node.children
    .map((child) => (isGroup(child) ? `(${describeCondition(child, fields, operators)})`
      : describeCondition(child, fields, operators)))
    .join(joiner)
}

/** 规则状态展示：只有 ACTIVE 且 effective===true 才允许显示“已生效”。 */
export function statusPresentation(status: string, effective: boolean): {
  label: string; color: string; effective: boolean; hint: string
} {
  switch (status) {
    case 'ACTIVE':
      return effective
        ? { label: '已生效 · ACTIVE', color: 'green', effective: true,
          hint: 'Compiler 已下发执行输入，Solver/Validator 执行条件完整。' }
        : { label: '待确认 · ACTIVE?', color: 'gold', effective: false,
          hint: '状态异常：effective=false 不得视为已生效，请重新编译。' }
    case 'PARTIAL':
      return { label: '部分支持 · PARTIAL', color: 'gold', effective: false,
        hint: '仅部分约束能力被支持，不得显示为完整生效。' }
    case 'REVIEW':
      return { label: '需人工复核 · REVIEW', color: 'orange', effective: false,
        hint: '未下发或缺少权威裁决能力，不得伪装生效。' }
    case 'UNSUPPORTED':
      return { label: '不支持 · UNSUPPORTED', color: 'red', effective: false,
        hint: '当前 Solver 与 Validator 均不支持该效果，未下发。' }
    case 'DISABLED':
      return { label: '已停用 · DISABLED', color: 'default', effective: false,
        hint: '规则已停用，不参与编译与执行。' }
    default:
      return { label: status || '未知', color: 'default', effective: false,
        hint: '未知状态按未生效处理。' }
  }
}

/** 严重级别展示映射。 */
export const SEVERITY_LABEL: Record<string, string> = {
  HARD: 'HARD 硬约束',
  SOFT: 'SOFT 软约束',
  PREFERENCE: '优化偏好',
}

/** 安全解析测试用例 JSON；失败返回可读错误，不抛异常。 */
export function parseTestPackages(text: string): { ok: true; rows: Array<Record<string, unknown>> }
  | { ok: false; error: string } {
  try {
    const parsed = JSON.parse(text)
    if (!Array.isArray(parsed)) return { ok: false, error: '测试货物必须是 JSON 数组' }
    return { ok: true, rows: parsed as Array<Record<string, unknown>> }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : 'JSON 解析失败' }
  }
}

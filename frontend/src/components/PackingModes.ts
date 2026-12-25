/**
 * 智能装箱工作站 · 四模式定义与切换保护。
 *
 * 这里只放纯函数/常量：模式名、适用场景、切换确认规则。UI 与状态仍由
 * SimplePacking 持有，避免复制第二套业务状态机。
 */
export type PackingMode = 'basic' | 'full' | 'pro' | 'manual'

export type PackingModeCard = {
  key: PackingMode
  code: string
  title: string
  /**
   * 卡片上的完整导航文本。历史上它只存在于被删除的 Segmented 里，
   * 而一批真机用例用 getByText('A · 基础装箱', exact) 切模式。把这段文本
   * 移到卡片上，既保留唯一入口，又让既有交互与断言零回归。
   */
  navLabel: string
  desc: string
  tone: 'primary' | 'secondary'
}

export const PACKING_MODE_CARDS: PackingModeCard[] = [
  { key: 'basic', code: 'A', title: '基础装箱', navLabel: 'A · 基础装箱', desc: '快速生成基础可行布局，查看装载数量与空间利用', tone: 'secondary' },
  { key: 'full', code: 'B', title: '满载寻优', navLabel: 'B · 满载寻优（规则驱动）', desc: '按客户规则驱动求解，展示规则满足与未满足原因', tone: 'secondary' },
  { key: 'pro', code: 'B+', title: '专业满载寻优', navLabel: 'B+ · 专业满载寻优', desc: '重量感知、多目标评价、多策略与多方案比较', tone: 'primary' },
  { key: 'manual', code: 'M', title: '人工自主装柜', navLabel: 'M · 人工自主装柜', desc: '三维主导作业，物理辅助、独立验证后提交正式方案', tone: 'primary' },
]

/**
 * 只有 M 模式的本地人工草稿会因切换模式而卸载丢失；解析结果和自动求解结果
 * 保存在 SimplePacking 父组件中，切换页签不会清空。
 */
export function needsModeSwitchConfirmation(
  from: PackingMode,
  to: PackingMode,
  manualDirty: boolean,
): boolean {
  return from === 'manual' && to !== from && manualDirty
}

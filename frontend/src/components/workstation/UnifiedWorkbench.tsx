/**
 * V4.1 统一三维主工作区。
 *
 * 产品壳层中**唯一**挂载 SceneEngine 的正式入口：左侧 Cargo Dock（箱单上传、
 * 识别结果、待装/未装货物池、手动添加）、中央三维场景、右侧 Inspector（集装箱
 * 配置、求解参数、货物属性、质量关卡）都在这里收口。
 *
 * 边界：本组件与 PhysicsLabPanel 都是交互/展示草稿层，不写 Canonical Plan；
 * 合法性仍由服务端 Validator 与正式 Plan 生命周期裁决。
 */
import type { ReactNode } from 'react'
import { Button, Empty, Tag, Tooltip, Typography } from 'antd'
import SharedWorkbenchOverlay from './SharedWorkbenchOverlay'
import type { SharedLabContext } from './workstationSession'
import type { LabSession } from '../loading3d/lab/labSession'
import type { ManipulationMode } from '../loading3d/lab/manipulationModes'

const { Text } = Typography

/** P3.1：共享草稿 → 正式人工方案（V351）提交/预览条。 */
export type FormalSubmitView = {
  /** 当前上下文是否支持正式提交（仅人工方案 M 模式且 plan 仍可编辑）。 */
  available: boolean
  /** 共享草稿相对正式方案快照的差异项数（新增 + 移动 + 移出）。 */
  dirtyCount: number
  busy: 'preview' | 'commit' | null
  canSubmit: boolean
  blockedReason?: string | null
  notice?: { kind: 'ok' | 'warn' | 'error' | 'info'; text: string } | null
  onPreview: () => void
  onSubmit: () => void
  onRefresh: () => void
}

type Props = {
  open: boolean
  context: SharedLabContext | null
  sessionWrap: { key: string; session: LabSession } | null
  manipMode: ManipulationMode | null
  selectedId: string | null
  active: boolean
  draftVersion: number
  cargoStale: boolean
  onSessionChange: (session: LabSession) => void
  onManipModeChange: (mode: ManipulationMode | null) => void
  onSelectedIdChange: (id: string | null) => void
  onActiveChange: (active: boolean) => void
  onClose: () => void
  rebuildBlockedReason?: string | null
  rebuilding?: boolean
  onRebuildFromCurrent?: () => void | Promise<void>
  containerOptions?: Array<{ slot: number; label: string; count: number }>
  onSwitchContainer?: (slot: number) => void
  /** 左 Cargo Dock 注入内容：箱单上传、识别结果、手动添加、锚点提示。 */
  cargoDock: ReactNode
  /** 右 Inspector 注入内容：集装箱配置、求解参数、质量关卡入口。 */
  inspectorExtra?: ReactNode
  /** 无方案上下文时的引导标题/说明（仍保留左侧箱单上传区）。 */
  emptyTitle?: string
  emptyHint?: string
  modeLabel?: string
  /** 无场景时显示在中央区域的业务内容（M 模式：人工方案创建/确认面板）。 */
  emptyStageContent?: ReactNode
  /** 正式提交条（M 模式共享三维 → 正式 V351 方案）。 */
  formal?: FormalSubmitView | null
  /**
   * P3.1：产品壳层内嵌模式。可见外壳（工具栏/提交条/空态/货物面板）由
   * ConfigurableWorkbench 的 Dockview 插槽提供，这里只负责挂载唯一场景引擎
   * （PhysicsLabPanel 通过 Portal 投递到插槽），不再在隐藏宿主里重复渲染
   * 一份货物面板/Inspector DOM（避免重复 testid 与状态分叉）。
   */
  headless?: boolean
}

export default function UnifiedWorkbench({
  open, context, sessionWrap, cargoDock, inspectorExtra,
  emptyTitle = '尚无已锚定的三维方案',
  emptyHint = '请在左侧上传箱单并运行求解，或从空柜开始人工装载；生成正式方案后会自动载入唯一三维场景。',
  modeLabel,
  emptyStageContent,
  formal,
  headless = false,
  ...shared
}: Props) {
  const hasScene = Boolean(open && context && sessionWrap)
  // 唯一的三维场景挂载点：headless 外壳与完整外壳共用同一个 Overlay 实例，
  // 任一时刻只渲染其中一套（不会出现两个场景引擎）。
  const overlay = (
    <SharedWorkbenchOverlay
      open={open}
      context={context}
      sessionWrap={sessionWrap}
      embedded
      dockExtra={cargoDock}
      inspectorExtra={inspectorExtra}
      {...shared}
    />
  )
  if (headless) {
    if (!hasScene) return null
    return (
      <section
        className="wb3-unified wb3-unified--headless"
        data-testid="unified-workbench"
        data-has-scene="1"
        data-headless="1"
        data-source-mode={context?.sourceMode ?? 'EMPTY'}
        hidden
      >
        <div className="wb3-unified__body">{overlay}</div>
      </section>
    )
  }
  return (
    <section
      className="wb3-unified"
      data-testid="unified-workbench"
      data-has-scene={hasScene ? '1' : '0'}
      data-source-mode={context?.sourceMode ?? 'EMPTY'}
    >
      <div className="wb3-unified__head">
        <span className="wb3-unified__eyebrow">唯一正式三维场景</span>
        <Tag color="blue" className="wb3-unified__tag">SceneEngine</Tag>
        <Tag className="wb3-unified__tag">交互草稿层 · 不直接写正式 Plan</Tag>
        {modeLabel && <Tag className="wb3-unified__tag">{modeLabel}</Tag>}
        {context && (
          <span className="wb3-unified__identity" data-testid="unified-plan-identity">
            方案 {(context.planId || '').slice(0, 8)} · rev {context.planRevision ?? '—'}
            {' · '}hash {(context.planHash || '').slice(0, 8)} · {context.containerLabel} · {context.code}
          </span>
        )}
        <span className="wb3-unified__spacer" />
        {formal && context && (
          <div
            className="wb3-unified__formal"
            data-testid="unified-formal-bar"
            data-dirty-count={formal.dirtyCount}
            data-busy={formal.busy ?? 'idle'}
            data-available={formal.available ? '1' : '0'}
          >
            <span className="wb3-unified__formal-state" data-testid="unified-formal-state">
              {!formal.available
                ? (formal.blockedReason || '当前方案上下文不支持直接提交')
                : formal.dirtyCount > 0
                  ? `共享草稿有 ${formal.dirtyCount} 项改动待提交到正式方案`
                  : '共享草稿与正式方案一致'}
            </span>
            <Tooltip title={formal.blockedReason || (formal.dirtyCount === 0 ? '没有待提交的改动' : '服务端只读预览：不写版本、不写方案')}>
              <Button
                size="small"
                data-testid="unified-preview-formal"
                disabled={!formal.available || formal.busy !== null || formal.dirtyCount === 0}
                loading={formal.busy === 'preview'}
                onClick={formal.onPreview}
              >
                预览校验
              </Button>
            </Tooltip>
            <Tooltip title={formal.blockedReason || (formal.dirtyCount === 0 ? '没有待提交的改动' : '按当前草稿写入正式人工方案并跑服务端复验')}>
              <Button
                size="small"
                type="primary"
                data-testid="unified-submit-formal"
                disabled={!formal.available || formal.busy !== null || !formal.canSubmit || formal.dirtyCount === 0}
                loading={formal.busy === 'commit'}
                onClick={formal.onSubmit}
              >
                提交到正式方案
              </Button>
            </Tooltip>
            <Button size="small" data-testid="unified-refresh-formal" disabled={formal.busy !== null} onClick={formal.onRefresh}>
              刷新方案
            </Button>
          </div>
        )}
        <Text type="secondary" className="wb3-unified__legal-note">
          合法性以服务端 Validator 为准 · 正式应用仍走 preview / Validator / confirm
        </Text>
      </div>
      {formal?.notice && (
        <div
          className={`wb3-unified__formal-notice is-${formal.notice.kind}`}
          data-testid="unified-formal-notice"
          data-kind={formal.notice.kind}
          role="status"
        >
          {formal.notice.text}
        </div>
      )}

      {hasScene ? (
        <div className="wb3-unified__body">{overlay}</div>
      ) : (
        <div className="wb3-unified__empty" data-testid="unified-workbench-empty">
          <aside className="wb3-unified__empty-dock" data-testid="unified-workbench-empty-dock">
            {cargoDock}
          </aside>
          <div className="wb3-unified__empty-stage" data-stage-kind={emptyStageContent ? 'business' : 'empty'}>
            {emptyStageContent ?? (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={(
                  <div>
                    <div style={{ fontWeight: 600, marginBottom: 4 }}>{emptyTitle}</div>
                    <div style={{ fontSize: 12, color: '#64748b', maxWidth: 420 }}>{emptyHint}</div>
                  </div>
                )}
              />
            )}
          </div>
        </div>
      )}
    </section>
  )
}

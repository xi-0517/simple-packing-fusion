/**
 * 工作站共享三维调整工作区。
 *
 * PhysicsLabPanel 只在文件底部挂载一次，模式切换不会卸载它；拖入、取出、
 * Gizmo、Undo/Redo 全部复用实验室已有实现，这里只负责把上下文与受控状态
 * 接到四模式共享的会话层。
 */
import type { ReactNode } from 'react'
import PhysicsLabPanel from '../loading3d/lab/PhysicsLabPanel'
import type { LabSession } from '../loading3d/lab/labSession'
import type { ManipulationMode } from '../loading3d/lab/manipulationModes'
import type { SharedLabContext } from './workstationSession'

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
  /** 同一方案下的柜位清单；切换只换上下文，不卸载共享三维引擎。 */
  containerOptions?: Array<{ slot: number; label: string; count: number }>
  onSwitchContainer?: (slot: number) => void
  /** V4.1: mounted as the single embedded workspace inside the product shell. */
  embedded?: boolean
  dockExtra?: ReactNode
  inspectorExtra?: ReactNode
}

export default function SharedWorkbenchOverlay({
  open, context, sessionWrap, manipMode, selectedId, active, draftVersion, cargoStale,
  onSessionChange, onManipModeChange, onSelectedIdChange, onActiveChange, onClose,
  rebuildBlockedReason, rebuilding, onRebuildFromCurrent,
  containerOptions, onSwitchContainer,
  embedded = false, dockExtra, inspectorExtra,
}: Props) {
  if (!open || !context || !sessionWrap) return null
  return (
    <div
      data-testid="workstation-shared-lab"
      data-plan-id={context.planId}
      data-slot={context.slot}
      data-container-id={context.containerId}
      data-container-label={context.containerLabel}
      data-source-mode={context.sourceMode}
      data-embedded={embedded ? '1' : '0'}
      className={embedded ? 'wb3-unified__scene-wrap' : undefined}
      style={embedded ? undefined : { marginTop: 12 }}
    >
      {containerOptions && containerOptions.length > 1 && (
        <div data-testid="workstation-container-tabs" style={{ marginBottom: 6 }}>
          {containerOptions.map((item) => (
            <button
              type="button"
              key={item.slot}
              data-testid={`workstation-container-${item.slot}`}
              data-active={item.slot === context.slot ? '1' : '0'}
              onClick={() => onSwitchContainer?.(item.slot)}
              style={{
                marginRight: 6, padding: '2px 8px', cursor: 'pointer',
                border: item.slot === context.slot ? '1px solid #1677ff' : '1px solid #d9d9d9',
                background: item.slot === context.slot ? '#e6f4ff' : '#fff',
                borderRadius: 4, fontSize: 11,
              }}
            >
              {item.label}
            </button>
          ))}
        </div>
      )}
      <div
        data-testid="workstation-shared-session"
        data-plan-id={context.planId}
        data-slot={context.slot}
        data-container-id={context.containerId}
        data-manip-mode={manipMode ?? 'off'}
        data-cargo-stale={cargoStale ? '1' : '0'}
        data-selected-id={selectedId ?? ''}
        data-active={active ? '1' : '0'}
        data-draft-version={draftVersion}
        data-history-length={sessionWrap.session.history.length}
        data-place-count={sessionWrap.session.placements.length}
        style={{ fontSize: 11, color: '#64748b', marginBottom: 6 }}
      >
        共享草稿 · {context.code} · 柜位 {context.slot + 1} · 草稿版本 {draftVersion}
        {' · '}操控 {manipMode ?? 'off'} · 已放 {sessionWrap.session.placements.length} 件
      </div>
      <PhysicsLabPanel
        key={context.key}
        interior={context.interior}
        slot={context.slot}
        coords={context.coords}
        packages={context.packages}
        planId={context.planId}
        planHash={context.planHash}
        planRevision={context.planRevision}
        cargoSourceNote={context.cargoSourceNote}
        rebuildBlockedReason={rebuildBlockedReason}
        rebuilding={rebuilding}
        onRebuildFromCurrent={onRebuildFromCurrent}
        session={sessionWrap.session}
        onSessionChange={onSessionChange}
        manipMode={manipMode}
        onManipModeChange={onManipModeChange}
        selectedId={selectedId}
        onSelectedIdChange={onSelectedIdChange}
        onActiveChange={onActiveChange}
        onExit={onClose}
        embedded={embedded}
        dockExtra={dockExtra}
        inspectorExtra={inspectorExtra}
      />
    </div>
  )
}

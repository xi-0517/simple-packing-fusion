/**
 * V5.6.1 · Dockview 与 PhysicsLabPanel 之间的稳定宿主桥。
 *
 * 关键约束：SceneEngine / LabSession / 指针事件都必须留在 PhysicsLabPanel 的
 * 单一 React 父树中；Dockview 只负责空间组织。这里创建一次性的持久化 DOM 节点，
 * Dockview 面板渲染器只负责把同一节点 appendChild 到当前可见容器中，
 * 因此拖动、停靠、Tab 切换都不会重建 WebGL 画布或丢失草稿历史。
 */
import { createContext, useContext } from 'react'

export type DockSlotKey = 'dock' | 'stage' | 'dockbar' | 'inspector'

export type DockSlots = {
  dock: HTMLDivElement
  stage: HTMLDivElement
  dockbar: HTMLDivElement
  inspector: HTMLDivElement
}

export type DockActions = {
  undo?: () => void
  redo?: () => void
  resetScene?: () => void
}

export type DockSlotsContextValue = {
  slots: DockSlots
  actions: DockActions
  registerActions: (actions: DockActions) => void
}

export function createDockSlots(): DockSlots {
  const make = (key: DockSlotKey) => {
    const el = document.createElement('div')
    el.className = `v561-slot v561-slot--${key}`
    el.dataset.v561Slot = key
    el.style.width = '100%'
    el.style.height = key === 'dockbar' ? 'auto' : '100%'
    el.style.minHeight = '0'
    return el
  }
  return { dock: make('dock'), stage: make('stage'), dockbar: make('dockbar'), inspector: make('inspector') }
}

export const DockSlotsContext = createContext<DockSlotsContextValue | null>(null)

export function useDockSlots(): DockSlotsContextValue | null {
  return useContext(DockSlotsContext)
}

/** 在 Dockview 面板内挂载持久化 slot 节点；重复 mount 时只是重新 append，不重建内容。 */
export function SlotHost({ slot, testId, className = '' }: { slot: HTMLDivElement; testId: string; className?: string }) {
  return (
    <div
      className={`v561-slot-host ${className}`.trim()}
      data-testid={testId}
      style={{ width: '100%', height: '100%', minHeight: 0, overflow: 'hidden' }}
      ref={(el) => { if (el && el.firstChild !== slot) el.appendChild(slot) }}
    />
  )
}

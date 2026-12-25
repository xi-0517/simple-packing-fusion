/**
 * V5.6.1 · 可配置装箱工作台（Dockview 8.11.1）。
 *
 * 职责边界：只做空间组织、布局编辑与持久化，不持有业务数据、不求解、不改 Validator。
 * 中央 3D Viewport 通过持久化 DOM slot 挂载既有 PhysicsLabPanel / SceneEngine，
 * 因此拖动、停靠、Tab 切换、缩放均不重建 WebGL 场景，也不丢失草稿与撤销历史。
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Alert, Badge, Button, Empty, Segmented, Select, Space, Tag, Tooltip, Typography } from 'antd'
import {
  AppstoreOutlined, BranchesOutlined, CheckCircleOutlined, ContainerOutlined,
  DownOutlined, EditOutlined, FileTextOutlined, FullscreenExitOutlined, FullscreenOutlined,
  HistoryOutlined, PlayCircleOutlined, RedoOutlined, ReloadOutlined, SaveOutlined, UndoOutlined,
} from '@ant-design/icons'
import { DockviewReact, themeLight, type DockviewApi, type DockviewReadyEvent, type DockviewWillDropEvent, type IDockviewPanelProps } from 'dockview-react'
import type { SerializedDockview } from 'dockview-react'
import 'dockview-react/dist/styles/dockview.css'
import '../../../design/tokens.css'
import './v561.css'
import { DockSlotsContext, SlotHost, createDockSlots, type DockActions, type DockSlotKey } from './dockSlots'
import { CORE_PANEL_ID, PANEL_IDS, clearStoredLayout, layoutStorageKey, loadStoredLayout, saveStoredLayout, type PanelId } from './layoutStorage'
import { formatNum, formatPct, type V1AuthorityMetrics } from '../v1Metrics'
import type { V1SolveMode } from '../V1WorkbenchShell'
import DiagnosticsPanel, { type UnplacedRow } from './DiagnosticsPanel'
import type { ParseAlert } from '../../../pages/simplePackingAlerts'
import type { SimpleSolveResult } from '../../../api/simplePacking'

const { Text } = Typography

const PANEL_TITLES: Record<PanelId, string> = {
  'cargo-dock': 'Cargo Dock · 货物工作区',
  [CORE_PANEL_ID]: '3D Viewport · 三维工作空间',
  inspector: 'Inspector · 属性与操作',
  diagnostics: 'Diagnostics · 诊断与校验',
}

export type ConfigurableWorkbenchProps = {
  metrics: V1AuthorityMetrics
  notices?: ReactNode
  modeLabel: string
  solveMode: V1SolveMode
  onSolveModeChange: (mode: V1SolveMode) => void
  /** P0-4：求解前可见的权威箱型选择；切换同步更新求解参数与三维容器。 */
  containerCode: string
  containerOptions: Array<{ value: string; label: string }>
  onContainerCodeChange: (code: string) => void
  containerCount: number
  onContainerCountChange: (count: number) => void
  /** 与柜型/柜量同组展示的权威规则档案；切换同步影响求解输入。 */
  ruleId: string
  ruleOptions: Array<{ value: string; label: string }>
  onRuleChange: (id: string) => void
  onRunSolve: () => void
  /** 专业满载求解时请求展开诊断面板并切到「模式明细」，使 FullLoadPanel 挂载生效。 */
  revealModeToken?: number
  solveDisabledReason?: string
  solving?: boolean
  onTakeoverPlan: () => void
  onStartEmpty: () => void
  takeoverDisabledReason?: string
  emptyDisabledReason?: string
  manualActive?: boolean
  onExitManual?: () => void
  onOpenReport: () => void
  onOpenInspection: () => void
  onOpenIssues: () => void
  reportModal?: ReactNode
  inspectionDrawer?: ReactNode
  issuesDrawer?: ReactNode
  onOpenLibrary?: () => void
  onNavigate?: (page: string) => void
  /** 既有 UnifiedWorkbench 全部 props（保持 SceneEngine 与会话完全不变）。 */
  unifiedProps: {
    open: boolean
    context: unknown
    sessionWrap: { key: string; session: { history: unknown[]; placements: unknown[] } } | null
    manipMode: unknown
    selectedId: string | null
    active: boolean
    draftVersion: number
    cargoStale: boolean
    onSessionChange: (session: never) => void
    onManipModeChange: (mode: never) => void
    onSelectedIdChange: (id: string | null) => void
    onActiveChange: (active: boolean) => void
    onClose: () => void
    rebuildBlockedReason?: string | null
    rebuilding?: boolean
    onRebuildFromCurrent?: () => void | Promise<void>
    containerOptions?: Array<{ slot: number; label: string; count: number }>
    onSwitchContainer?: (slot: number) => void
    cargoDock: ReactNode
    inspectorExtra?: ReactNode
    emptyTitle?: string
    emptyHint?: string
    modeLabel?: string
  }
  /** Diagnostics 数据（严格来自后端权威字段）。 */
  unplacedRows: UnplacedRow[]
  parseAlerts: ParseAlert[]
  runRecord?: SimpleSolveResult['run_record']
  authorityVal?: Record<string, unknown> | null
  modeContent?: ReactNode
  userIdentity: string
  /** 外部渲染 UnifiedWorkbench/PhysicsLabPanel 的容器；由 SimplePacking 注入避免循环依赖。 */
  renderEngine: () => ReactNode
  /** P3.1：无场景时中央区域显示的业务内容（M 模式：人工方案创建与确认面板）。 */
  emptyStageContent?: ReactNode
  /** P3.1：共享草稿 → 正式方案 的可见提交条（放在顶部工具栏下方，不随隐藏引擎宿主消失）。 */
  formalBar?: ReactNode
}

function deliveryVisual(eligible: boolean | null, validatorStatus: string | null) {
  if (eligible === true) return { text: 'DELIVERABLE · 可交付', cls: 'v561-status--deliverable' }
  if (eligible === false) return { text: 'NOT DELIVERABLE · 不可交付', cls: 'v561-status--violation' }
  if (validatorStatus === 'GEOMETRY_FEASIBLE' || validatorStatus === 'FILL_COMPLETE') {
    return { text: 'FEASIBLE · 几何可行（未判定交付）', cls: 'v561-status--feasible' }
  }
  if (validatorStatus === 'CONDITIONAL') return { text: 'CONDITIONAL · 有条件可行', cls: 'v561-status--conditional' }
  return { text: '—（未判定）', cls: 'v561-status--idle' }
}

export default function ConfigurableWorkbench(props: ConfigurableWorkbenchProps) {
  const {
    metrics, notices, modeLabel, solveMode, onSolveModeChange, onRunSolve, revealModeToken,
    containerCode, containerOptions, onContainerCodeChange,
    containerCount, onContainerCountChange,
    ruleId, ruleOptions, onRuleChange,
    solveDisabledReason, solving, onTakeoverPlan, onStartEmpty, takeoverDisabledReason,
    emptyDisabledReason, manualActive, onExitManual, onOpenReport, onOpenInspection,
    onOpenIssues, reportModal, inspectionDrawer, onOpenLibrary, onNavigate,
    unifiedProps, unplacedRows, parseAlerts, runRecord, authorityVal,
    modeContent, userIdentity, renderEngine, emptyStageContent, formalBar,
  } = props

  const slots = useMemo(() => createDockSlots(), [])
  const [editMode, setEditMode] = useState(false)
  const [stageMaximized, setStageMaximized] = useState(false)
  const [hiddenPanels, setHiddenPanels] = useState<PanelId[]>(['diagnostics'])
  const [activeDiagTab, setActiveDiagTab] = useState('validator')
  const [configDropdown, setConfigDropdown] = useState<'container' | 'count' | 'rule' | null>(null)
  const [layoutNotice, setLayoutNotice] = useState<string | null>(null)
  const [canUndo, setCanUndo] = useState(false)
  const [canRedo, setCanRedo] = useState(false)
  const [isMobile, setIsMobile] = useState(() => typeof window !== 'undefined' && window.innerWidth <= 767)
  const [mobileOrder, setMobileOrder] = useState<PanelId[]>(['cargo-dock', CORE_PANEL_ID, 'inspector', 'diagnostics'])
  const apiRef = useRef<DockviewApi | null>(null)
  const defaultLayoutRef = useRef<SerializedDockview | null>(null)
  const storageKey = useMemo(() => layoutStorageKey(userIdentity), [userIdentity])
  const actionsRef = useRef<DockActions>({})

  const registerActions = useCallback((actions: DockActions) => {
    actionsRef.current = { ...actionsRef.current, ...actions }
  }, [])

  const contextValue = useMemo(() => ({
    slots, actions: actionsRef.current, registerActions,
  }), [slots, registerActions])

  // Diagnostics 节点通过 ref 传递给稳定的 Dockview 面板渲染器：
  // Dockview params 会被 toJSON() 序列化，严禁把 React 元素写进 params，否则 fromJSON 恢复会白屏（React #31）。
  const diagnosticsNode = useMemo(() => (
    <DiagnosticsPanel
      metrics={metrics}
      unplacedRows={unplacedRows}
      parseAlerts={parseAlerts}
      runRecord={runRecord}
      authorityVal={authorityVal}
      inspectionDrawer={inspectionDrawer}
      modeContent={modeContent}
      activeTab={activeDiagTab}
      onTabChange={setActiveDiagTab}
    />
  ), [metrics, unplacedRows, parseAlerts, runRecord, authorityVal, inspectionDrawer, modeContent, activeDiagTab])
  const diagnosticsNodeRef = useRef<ReactNode>(null)
  diagnosticsNodeRef.current = diagnosticsNode
  const diagRevisionRef = useRef(0)

  const components = useMemo(() => ({
    'cargo-dock': (_p: IDockviewPanelProps) => <SlotHost slot={slots.dock} testId="v561-panel-cargo" />,
    [CORE_PANEL_ID]: (_p: IDockviewPanelProps) => (
      <div className="v561-stage-host">
        <SlotHost slot={slots.stage} testId="v561-panel-stage" className="v561-stage-host__stage" />
        <SlotHost slot={slots.dockbar} testId="v561-panel-dockbar" className="v561-stage-host__dockbar" />
      </div>
    ),
    inspector: (_p: IDockviewPanelProps) => <SlotHost slot={slots.inspector} testId="v561-panel-inspector" />,
    diagnostics: (_p: IDockviewPanelProps<{ revision?: number }>) => (
      <div className="v561-diag-host" data-testid="v561-panel-diagnostics">{diagnosticsNodeRef.current}</div>
    ),
  }), [slots])

  const parkSlots = useCallback(() => {
    const parking = document.createElement('div')
    parking.dataset.v561Parking = '1'
    ;([slots.dock, slots.stage, slots.dockbar, slots.inspector] as HTMLDivElement[]).forEach((el) => {
      if (el.parentElement) parking.appendChild(el)
    })
  }, [slots])

  const applyCoreConstraints = useCallback((api: DockviewApi) => {
    const core = api.getPanel(CORE_PANEL_ID)
    core?.group.api.setConstraints({ minimumWidth: 420, minimumHeight: 340 })
    api.getPanel('cargo-dock')?.group.api.setConstraints({ minimumWidth: 220 })
    api.getPanel('inspector')?.group.api.setConstraints({ minimumWidth: 240 })
  }, [])

  const buildDefault = useCallback((api: DockviewApi) => {
    parkSlots()
    api.closeAllGroups()
    // 默认布局：左 Cargo Dock + 中央最大 3D Viewport + 右 Inspector + 底部 Diagnostics（默认隐藏）
    api.addPanel({ id: 'cargo-dock', component: 'cargo-dock', title: PANEL_TITLES['cargo-dock'],
      position: { direction: 'left' }, initialWidth: 260 })
    api.addPanel({ id: CORE_PANEL_ID, component: CORE_PANEL_ID, title: PANEL_TITLES[CORE_PANEL_ID],
      position: { referencePanel: 'cargo-dock', direction: 'right' }, initialWidth: 820 })
    api.addPanel({ id: 'inspector', component: 'inspector', title: PANEL_TITLES.inspector,
      position: { referencePanel: CORE_PANEL_ID, direction: 'right' }, initialWidth: 270 })
    api.addPanel({ id: 'diagnostics', component: 'diagnostics', title: PANEL_TITLES.diagnostics,
      position: { referencePanel: CORE_PANEL_ID, direction: 'below' }, initialHeight: 220 })
    applyCoreConstraints(api)
    api.getPanel('cargo-dock')?.group.api.setSize({ width: 300 })
    api.getPanel('inspector')?.group.api.setSize({ width: 270 })
    const panel = api.getPanel('diagnostics')
    if (panel) api.removePanel(panel)
    defaultLayoutRef.current = api.toJSON()
    setHiddenPanels(['diagnostics'])
    setStageMaximized(false)
  }, [applyCoreConstraints, parkSlots])

  const onReady = useCallback((event: DockviewReadyEvent) => {
    const api = event.api
    apiRef.current = api
    // 中央 3D Viewport 禁止被拖走/关闭；只可调整与其他面板的空间比例或最大化。
    api.onWillDragPanel((e) => {
      if (e.panel.id === CORE_PANEL_ID) e.nativeEvent.preventDefault()
    })
    const loaded = loadStoredLayout(storageKey)
    if (loaded.invalid) {
      setLayoutNotice('检测到无效或版本不兼容的布局配置，已自动回退默认布局。')
      clearStoredLayout(storageKey)
    }
    if (loaded.layout) {
      try {
        parkSlots()
        api.fromJSON(loaded.layout.dockview, { reuseExistingPanels: true })
        applyCoreConstraints(api)
        const hidden = loaded.layout.hiddenPanels || []
        hidden.forEach((id) => {
          const p = api.getPanel(id)
          if (p) api.removePanel(p)
        })
        setHiddenPanels(hidden)
        if (loaded.layout.activeTab) setActiveDiagTab(loaded.layout.activeTab)
        // 确保核心面板存在，否则回退默认
        if (!api.getPanel(CORE_PANEL_ID)) buildDefault(api)
      } catch {
        setLayoutNotice('布局恢复失败，已自动回退默认布局。')
        buildDefault(api)
      }
    } else {
      buildDefault(api)
    }
  }, [applyCoreConstraints, buildDefault, parkSlots, storageKey])

  // 仅用可序列化的数值 revision 触发诊断面板重渲染，params 中不含任何 React 元素。
  useEffect(() => {
    const diag = apiRef.current?.getPanel('diagnostics')
    if (diag) diag.api.updateParameters({ revision: ++diagRevisionRef.current })
  }, [diagnosticsNode])

  // 显式同步 DnD 开关：DockviewReact 首次挂载后仅靠 prop 变化不总是重绑内部 DnD 控制器。
  useEffect(() => {
    apiRef.current?.updateOptions({ disableDnd: !editMode })
  }, [editMode])

  useEffect(() => {
    const history = unifiedProps.sessionWrap?.session.history
    setCanUndo(Boolean(history && history.length > 0))
    setCanRedo(false)
  }, [unifiedProps.sessionWrap?.session.history.length, unifiedProps.draftVersion])

  useEffect(() => {
    const onResize = () => setIsMobile(window.innerWidth <= 767)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  const notify = useCallback((msg: string) => {
    setLayoutNotice(msg)
    window.setTimeout(() => setLayoutNotice(null), 5000)
  }, [])

  const showPanel = useCallback((id: PanelId) => {
    const api = apiRef.current
    if (!api) return
    if (api.getPanel(id)) return
    api.addPanel({
      id, component: id, title: PANEL_TITLES[id],
      position: { referencePanel: CORE_PANEL_ID, direction: 'below' },
    })
    const p = api.getPanel(id)
    if (id === 'diagnostics' && p) p.api.updateParameters({ revision: ++diagRevisionRef.current })
    setHiddenPanels((prev) => prev.filter((x) => x !== id))
  }, [])

  const hidePanel = useCallback((id: PanelId) => {
    if (id === CORE_PANEL_ID) return
    const api = apiRef.current
    const p = api?.getPanel(id)
    if (p) api?.removePanel(p)
    setHiddenPanels((prev) => prev.includes(id) ? prev : [...prev, id])
  }, [])

  useEffect(() => {
    if (!revealModeToken) return
    showPanel('diagnostics')
    setActiveDiagTab('mode-detail')
  }, [revealModeToken, showPanel])

  const movePanel = useCallback((id: PanelId, reference: PanelId, position: 'left' | 'right' | 'top' | 'bottom' | 'center') => {
    const api = apiRef.current
    const p = api?.getPanel(id)
    const ref = api?.getPanel(reference)
    if (!p || !ref || id === reference) return
    // 面板级 moveTo 携带 panelId，可从 Tab 组中拆出单个面板；
    // group 级 moveTo 会把整个组（含同组其它 Tab）一起移动，无法拆分。
    p.api.moveTo({ group: ref.group, position })
    applyCoreConstraints(api!)
  }, [applyCoreConstraints])

  const toggleMaximize = useCallback((id: PanelId) => {
    const api = apiRef.current
    const p = api?.getPanel(id)
    if (!p) return
    if (p.group.api.isMaximized()) { p.group.api.exitMaximized(); setStageMaximized(false) }
    else { api?.maximizeGroup(p); setStageMaximized(id === CORE_PANEL_ID) }
  }, [])

  const saveLayout = useCallback(() => {
    const api = apiRef.current
    if (!api) return
    const json = api.toJSON()
    saveStoredLayout(storageKey, { dockview: json, hiddenPanels, activeTab: activeDiagTab })
    notify('布局已保存到当前用户浏览器本地配置。')
  }, [activeDiagTab, hiddenPanels, notify, storageKey])

  const resetDefault = useCallback(() => {
    const api = apiRef.current
    if (!api) return
    clearStoredLayout(storageKey)
    buildDefault(api)
    notify('已恢复默认工作台布局。')
  }, [buildDefault, notify, storageKey])

  const delivery = deliveryVisual(metrics.deliveryEligible, metrics.validatorStatus)
  const hasScene = Boolean(unifiedProps.open && unifiedProps.context && unifiedProps.sessionWrap)
  const noticeCount = unplacedRows.length + parseAlerts.filter((a) => a.severity === 'BLOCKING' || a.severity === 'NEEDS_REVIEW').length

  // 无场景时展示引导占位；有场景时 PhysicsLabPanel 的 Portal 接管同一 slot，不重建 DOM 节点。
  const emptyFallback = !hasScene ? (
    <>
      {createPortal(unifiedProps.cargoDock, slots.dock)}
      {createPortal(
        <div className="v561-empty-stage" data-testid="v561-empty-stage"
          data-stage-kind={emptyStageContent ? 'business' : 'empty'}>
          {emptyStageContent ?? (
            <div className="v561-empty-guide" data-testid="v561-empty-guide">
              <div className="v561-empty-guide__badge" aria-hidden="true"><ContainerOutlined /></div>
              <div className="v561-empty-guide__title">{unifiedProps.emptyTitle || '尚无已锚定的三维方案'}</div>
              <div className="v561-empty-guide__hint">
                {unifiedProps.emptyHint || '上传箱单并运行求解后，正式三维场景在此载入。'}
              </div>
              <ol className="v561-empty-guide__steps">
                <li>
                  <b>01</b>
                  <span><strong>录入货物</strong><em>上传 Excel 箱单，或在 Cargo Dock 手动添加 / 批量录入</em></span>
                </li>
                <li>
                  <b>02</b>
                  <span><strong>运行求解</strong><em>顶部「装箱配置」选好柜型规则后运行求解，方案自动载入唯一三维场景</em></span>
                </li>
                <li>
                  <b>03</b>
                  <span><strong>调整与提交</strong><em>在三维中自然拖放（路径可穿过，松手校验落点），经服务端 Validator 复验后提交正式方案</em></span>
                </li>
              </ol>
            </div>
          )}
        </div>, slots.stage)}
      {createPortal(
        <div className="v561-empty-inspector" data-testid="v561-empty-inspector">
          <div className="v561-empty-inspector__title">当前工作区</div>
          <DescriptionsMini metrics={metrics} modeLabel={modeLabel} />
          {unifiedProps.inspectorExtra}
        </div>, slots.inspector)}
    </>
  ) : null

  return (
    <DockSlotsContext.Provider value={{ ...contextValue, actions: actionsRef.current }}>
      <div className={`v561-workbench lab-workstation${editMode ? ' v561-workbench--editing' : ''}`}
        data-testid="v561-workbench" data-edit-mode={editMode ? '1' : '0'} data-has-scene={hasScene ? '1' : '0'}
        data-stage-maximized={stageMaximized ? '1' : '0'}>
        {/* 顶部全局工具栏：固定，不参与自由拖动 */}
        <header className="v561-toolbar" data-testid="v561-toolbar"
          data-container-code={containerCode} data-container-count={containerCount}>
          <div className="v561-toolbar__brand">
            <span className="v561-toolbar__logo"><ContainerOutlined /></span>
            <span className="v561-toolbar__name">智能装箱工作站</span>
            <span className="v561-toolbar__context" title={`${metrics.fileName || '等待上传箱单'} · ${metrics.ruleLabel || '通用规则'}`}>
              <b className="ds-num">{metrics.contextLabel || '40GP × 1'}</b>
              <i aria-hidden="true">·</i>
              <span>{metrics.ruleLabel || '通用规则'}</span>
            </span>
          </div>
          <div className="v561-toolbar__metrics" data-testid="v561-top-metrics">
            <span className="v561-kpi"><em>装载</em><b>{metrics.placedCount ?? '—'} / {metrics.totalCount ?? '—'} 件</b></span>
            <span className="v561-kpi"><em>地坪</em><b>{formatPct(metrics.floorUtilizationPct)}</b></span>
            <span className="v561-kpi"><em>载重</em><b>{formatNum(metrics.placedWeightKg)} / {formatNum(metrics.payloadLimitKg)} kg</b></span>
            <span className={`v561-status ${delivery.cls}`} data-testid="v561-delivery-status">{delivery.text}</span>
          </div>
          <div className="v561-toolbar__actions">
            <div className="v561-toolbar__group" role="group" aria-label="草稿历史">
              <Tooltip title="撤销三维草稿操作"><Button size="small" type="text" icon={<UndoOutlined />}
                aria-label="撤销" disabled={!canUndo} data-testid="v561-undo" onClick={() => actionsRef.current.undo?.()} /></Tooltip>
              <Tooltip title="重做三维草稿操作"><Button size="small" type="text" icon={<RedoOutlined />}
                aria-label="重做" disabled={!canRedo} data-testid="v561-redo" onClick={() => actionsRef.current.redo?.()} /></Tooltip>
            </div>
            <div className="v561-toolbar__sep" />
            <div className="v561-toolbar__group" role="group" aria-label="工作模式">
              {manualActive
                ? <Button size="small" data-testid="v561-exit-manual" onClick={onExitManual}>退出人工调整</Button>
                : <Tooltip title={takeoverDisabledReason || '从已有方案接管，或从空柜开始人工方案'}>
                    <Button size="small" icon={<BranchesOutlined />} disabled={Boolean(takeoverDisabledReason)}
                      data-testid="v561-manual-adjust" onClick={onTakeoverPlan}>人工调整</Button>
                  </Tooltip>}
              <Button size="small" icon={<FileTextOutlined />} data-testid="v561-report" onClick={onOpenReport}>报告与交付</Button>
              <Tooltip title="打开诊断与校验面板">
                <Badge count={noticeCount} size="small" offset={[-2, 2]}>
                  <Button size="small" type={hiddenPanels.includes('diagnostics') ? 'default' : 'link'}
                    icon={<CheckCircleOutlined />} data-testid="v561-toggle-diagnostics"
                    onClick={() => hiddenPanels.includes('diagnostics') ? showPanel('diagnostics') : hidePanel('diagnostics')}>
                    诊断
                  </Button>
                </Badge>
              </Tooltip>
            </div>
            <div className="v561-toolbar__sep" />
            <div className="v561-toolbar__group" role="group" aria-label="工作台布局">
              <Button size="small" type={editMode ? 'primary' : 'default'} icon={<EditOutlined />}
                data-testid="v561-edit-layout" onClick={() => setEditMode(!editMode)}>
                {editMode ? '完成编辑' : '编辑布局'}
              </Button>
              <Tooltip title="保存布局到当前用户浏览器本地配置">
                <Button size="small" type="text" icon={<SaveOutlined />} aria-label="保存布局"
                  data-testid="v561-save-layout" onClick={saveLayout} />
              </Tooltip>
              <Tooltip title="恢复默认工作台布局">
                <Button size="small" type="text" icon={<ReloadOutlined />} aria-label="恢复默认布局"
                  data-testid="v561-reset-layout" onClick={resetDefault} />
              </Tooltip>
            </div>
          </div>
          {/* 求解配置条：柜型 / 柜量 / 规则 / 档位 / 求解 集中一处，求解前持续可见 */}
          <div className="v561-toolbar__config" data-testid="v561-config-group"
            data-container-code={containerCode} data-container-count={containerCount} data-rule-id={ruleId}>
            <span className="v561-toolbar__config-label">装箱配置</span>
            <Tooltip title="求解前切换集装箱型号（权威柜型定义，切换后需重新求解）">
              <Select
                size="small"
                value={containerCode}
                open={configDropdown === 'container'}
                onOpenChange={(o) => setConfigDropdown(o ? 'container' : null)}
                data-testid="v561-container-select"
                aria-label="集装箱型号"
                style={{ width: 200 }}
                options={containerOptions.length
                  ? containerOptions
                  : [{ value: containerCode, label: `${containerCode} · 加载中` }]}
                onChange={(v) => { setConfigDropdown(null); onContainerCodeChange(String(v)) }}
              />
            </Tooltip>
            <Tooltip title="求解前切换柜量（切换后需重新求解）">
              <Select
                size="small"
                value={containerCount}
                open={configDropdown === 'count'}
                onOpenChange={(o) => setConfigDropdown(o ? 'count' : null)}
                data-testid="v561-container-count"
                aria-label="集装箱数量"
                style={{ width: 78 }}
                options={Array.from(new Set([...Array.from({ length: 10 }, (_, i) => i + 1), containerCount]))
                  .sort((a, b) => a - b)
                  .map((n) => ({ value: n, label: `${n} 柜` }))}
                onChange={(v) => { setConfigDropdown(null); onContainerCountChange(Number(v)) }}
              />
            </Tooltip>
            <Tooltip title="求解前切换客户规则档案（切换后需重新求解）">
              <Select
                size="small"
                value={ruleId}
                open={configDropdown === 'rule'}
                onOpenChange={(o) => setConfigDropdown(o ? 'rule' : null)}
                data-testid="v561-rule-select"
                aria-label="客户规则"
                style={{ width: 220 }}
                options={ruleOptions.length
                  ? ruleOptions
                  : [{ value: ruleId, label: ruleId === 'generic' ? '通用规则' : ruleId }]}
                onChange={(v) => { setConfigDropdown(null); onRuleChange(String(v)) }}
              />
            </Tooltip>
            <Segmented size="small" value={solveMode} data-testid="v561-solve-mode"
              options={[{ label: '基础', value: 'basic' }, { label: '专业满载', value: 'pro' }]}
              onChange={(v) => onSolveModeChange(v as V1SolveMode)} />
            <Tooltip title={solveDisabledReason || undefined}>
              <Button size="small" type="primary" icon={<PlayCircleOutlined />} loading={solving}
                disabled={Boolean(solveDisabledReason)} data-testid="v561-run-solve" onClick={onRunSolve}>运行求解</Button>
            </Tooltip>
            <span className="v561-toolbar__config-hint">切换柜型/柜量/规则后请重新求解</span>
          </div>
        </header>

        {notices && <div className="v561-notices">{notices}</div>}
        {formalBar && <div className="v561-formalbar" data-testid="v561-formalbar">{formalBar}</div>}
        {layoutNotice && <Alert className="v561-layout-notice" type="info" showIcon message={layoutNotice}
          closable onClose={() => setLayoutNotice(null)} data-testid="v561-layout-notice" />}

        {/* Dockview 工作区：桌面支持 Docking；移动端纵向堆叠 + 顺序调整 */}
        {!isMobile ? (
          <div className="v561-dockview lab-workstation" data-testid="v561-dockview">
            <DockviewReact
              className="v561-theme"
              theme={themeLight}
              onReady={onReady}
              components={components}
              dndStrategy="pointer"
              proportionalLayout
              disableDnd={!editMode}
              disableFloatingGroups
              singleTabMode="fullwidth"
              onWillDrop={(e: DockviewWillDropEvent) => {
                if (e.group?.activePanel?.id === CORE_PANEL_ID && e.position === 'center') {
                  e.nativeEvent.preventDefault()
                }
              }}
            />
          </div>
        ) : (
          <div className="v561-mobile" data-testid="v561-mobile-workbench">
            <div className="v561-mobile__order">
              <Text type="secondary" style={{ fontSize: 11 }}>模块顺序</Text>
              <Space size={4} wrap>
                {PANEL_IDS.map((id) => (
                  <Button key={id} size="small" type={hiddenPanels.includes(id) ? 'default' : 'primary'}
                    onClick={() => hiddenPanels.includes(id) ? showPanel(id) : hidePanel(id)}>
                    {id === CORE_PANEL_ID ? '3D' : id === 'cargo-dock' ? '货物' : id === 'inspector' ? '属性' : '诊断'}
                  </Button>
                ))}
                <Button size="small" icon={<DownOutlined />} onClick={() => setMobileOrder((o) => [...o.slice(1), o[0]])}>轮换</Button>
              </Space>
            </div>
            {mobileOrder.filter((id) => !hiddenPanels.includes(id)).map((id) => (
              <section key={id} className="v561-mobile__panel" data-testid={`v561-mobile-${id}`}>
                <div className="v561-mobile__head">{PANEL_TITLES[id]}</div>
                {id === 'cargo-dock' ? <SlotHost slot={slots.dock} testId="v561-panel-cargo" />
                  : id === CORE_PANEL_ID ? <div className="v561-stage-host">
                      <SlotHost slot={slots.stage} testId="v561-panel-stage" />
                      <SlotHost slot={slots.dockbar} testId="v561-panel-dockbar" />
                    </div>
                  : id === 'inspector' ? <SlotHost slot={slots.inspector} testId="v561-panel-inspector" />
                  : <div className="v561-diag-host">{diagnosticsNode}</div>}
              </section>
            ))}
          </div>
        )}

        {/* 编辑布局模式的操作条：暴露停靠、Tab 合并/拆分、尺寸、最大化、隐藏恢复 */}
        {editMode && !isMobile && (
          <div className="v561-editbar" data-testid="v561-editbar">
            <span className="v561-editbar__title">布局编辑</span>
            <Button size="small" data-testid="v561-op-inspector-left"
              onClick={() => movePanel('inspector', 'cargo-dock', 'left')}>Inspector → 左</Button>
            <Button size="small" data-testid="v561-op-inspector-bottom"
              onClick={() => movePanel('inspector', CORE_PANEL_ID, 'bottom')}>Inspector → 底部</Button>
            <Button size="small" data-testid="v561-op-merge-cargo"
              onClick={() => movePanel('inspector', 'cargo-dock', 'center')}>Inspector 合并至 Cargo Tab</Button>
            <Button size="small" data-testid="v561-op-split-inspector"
              onClick={() => movePanel('inspector', 'cargo-dock', 'right')}>拆分 Tab 组</Button>
            <Button size="small" data-testid="v561-op-maximize-stage"
              icon={<FullscreenOutlined />} onClick={() => toggleMaximize(CORE_PANEL_ID)}>最大化 3D</Button>
            <Button size="small" icon={<FullscreenExitOutlined />} onClick={() => {
              const p = apiRef.current?.getPanel(CORE_PANEL_ID)
              if (p?.group.api.isMaximized()) { p.group.api.exitMaximized(); setStageMaximized(false) }
            }}>恢复</Button>
            <Button size="small" data-testid="v561-op-toggle-cargo"
              onClick={() => hiddenPanels.includes('cargo-dock') ? showPanel('cargo-dock') : hidePanel('cargo-dock')}>
              {hiddenPanels.includes('cargo-dock') ? '显示 Cargo Dock' : '隐藏 Cargo Dock'}
            </Button>
            <Button size="small" onClick={saveLayout}>保存布局</Button>
            <Button size="small" onClick={resetDefault}>默认布局</Button>
          </div>
        )}

        {/* 隐藏的业务引擎宿主：PhysicsLabPanel 通过 Portal 将三个区域投递到 Dockview slots */}
        <div className="v561-engine-host">{renderEngine()}</div>
        {emptyFallback}
        {reportModal}
      </div>
    </DockSlotsContext.Provider>
  )
}

function DescriptionsMini({ metrics, modeLabel }: { metrics: V1AuthorityMetrics; modeLabel: string }) {
  return (
    <div className="v561-mini-summary">
      <div><span>当前模式</span><b>{modeLabel}</b></div>
      <div><span>Validator</span><b>{metrics.validatorStatus || '未执行'}</b></div>
      <div><span>未装</span><b>{metrics.unplacedCount ?? '—'} 件</b></div>
      <div><span>地坪</span><b>{formatPct(metrics.floorUtilizationPct)}</b></div>
    </div>
  )
}

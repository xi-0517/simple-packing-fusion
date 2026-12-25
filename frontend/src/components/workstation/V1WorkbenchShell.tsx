/**
 * UI V1 · 单一常驻智能装箱工作台外壳。
 *
 * 只编排信息架构与视觉，不持有任何业务数据，不发起任何求解/校验/导出请求：
 *   - L0 顶部任务头：唯一「运行求解」入口 + 唯一「人工调整」入口（双业务路径）+「报告与交付」+ 工具入口
 *   - L1 顶部常驻指标栏：严格展示后端权威字段，不自创三态、不自拟阈值
 *   - L2 三栏网格：左货物栏 + 中央三维工作区 + 右配置/上下文栏
 *   - 方案检查 / 问题详情抽屉由调用方提供真实内容，不卸载三维画布
 *
 * 兼容既有 data-testid 与 railResize 变量（.wb3 / --wb3-rail-left/right）。
 */
import { useEffect, type ReactNode } from 'react'
import { Button, Drawer, Dropdown, Tooltip } from 'antd'
import {
  AppstoreOutlined, BranchesOutlined, DownOutlined, ExperimentOutlined,
  FileTextOutlined, FullscreenExitOutlined, FullscreenOutlined,
  HistoryOutlined, PlayCircleOutlined, PlusOutlined,
} from '@ant-design/icons'
import '../../design/ui-v1.css'
import { applySavedRails, resetRail, startRailResize } from '../../design/railResize'
import {
  EMPTY_V1_METRICS, VALIDATOR_STATUS_LABEL, formatNum, formatPct,
  validatorTone, type V1AuthorityMetrics,
} from './v1Metrics'

export type V1SolveMode = 'basic' | 'pro'

export type V1ShellProps = {
  metrics: V1AuthorityMetrics
  cargoRail: ReactNode
  children: ReactNode
  /** 左侧业务反馈（错误、接管提示） */
  notices?: ReactNode
  /** 唯一求解主操作 */
  solveMode: V1SolveMode
  onSolveModeChange: (mode: V1SolveMode) => void
  onRunSolve: () => void
  solveDisabledReason?: string
  solving?: boolean
  /** 唯一人工调整入口的两条业务路径 */
  onTakeoverPlan: () => void
  onStartEmpty: () => void
  takeoverDisabledReason?: string
  emptyDisabledReason?: string
  manualActive?: boolean
  onExitManual?: () => void
  /** 报告与交付 / 抽屉 */
  onOpenReport: () => void
  onOpenInspection: () => void
  onOpenIssues: () => void
  reportModal?: ReactNode
  inspectionDrawer?: ReactNode
  issuesDrawer?: ReactNode
  inspectionOpen: boolean
  issuesOpen: boolean
  onInspectionClose: () => void
  onIssuesClose: () => void
  /** 工具入口 */
  onOpenLibrary: () => void
  onNavigate?: (page: string) => void
  immersive: boolean
  onImmersiveChange: (v: boolean) => void
  leftCollapsed: boolean
  onLeftCollapsedChange: (v: boolean) => void
  rightCollapsed: boolean
  onRightCollapsedChange: (v: boolean) => void
  modeLabel: string
  /**
   * V4.1 unified workbench: the single PhysicsLabPanel below already carries its own
   * Cargo Dock (with the upload/recognition/manual-add content injected), so the shell's
   * separate left cargo column is hidden to avoid duplicate cargo pools.
   */
  hideCargoRail?: boolean
}

const CONTEXT_FIELDS = (m: V1AuthorityMetrics) => [
  m.contextLabel,
  m.fileName ? `箱单: ${m.fileName}` : '',
  m.ruleLabel ? `规则: ${m.ruleLabel}` : '',
].filter(Boolean).join(' · ')

export default function V1WorkbenchShell({
  metrics = EMPTY_V1_METRICS, cargoRail, children, notices,
  solveMode, onSolveModeChange, onRunSolve, solveDisabledReason, solving,
  onTakeoverPlan, onStartEmpty, takeoverDisabledReason, emptyDisabledReason,
  manualActive, onExitManual,
  onOpenReport, onOpenInspection, onOpenIssues,
  reportModal, inspectionDrawer, issuesDrawer,
  inspectionOpen, issuesOpen, onInspectionClose, onIssuesClose,
  onOpenLibrary, onNavigate, immersive, onImmersiveChange,
  leftCollapsed, onLeftCollapsedChange, rightCollapsed, onRightCollapsedChange,
  modeLabel, hideCargoRail = false,
}: V1ShellProps) {
  // 刷新后恢复用户拖拽宽度；沉浸式模式恢复 CSS 预设宽度，退出后恢复用户尺寸。
  useEffect(() => { applySavedRails(!immersive) }, [immersive])

  const deliveryText = metrics.deliveryEligible === null
    ? '—（未判定）'
    : metrics.deliveryEligible ? '可交付' : '不可交付'
  const deliveryTone = metrics.deliveryEligible === null
    ? 'idle'
    : metrics.deliveryEligible ? 'pass' : 'violation'
  const validatorText = metrics.validatorStatus
    ? (VALIDATOR_STATUS_LABEL[metrics.validatorStatus] ?? metrics.validatorStatus)
    : '未执行'
  const vTone = validatorTone(metrics.validatorStatus)

  const solveMenu = {
    items: [
      { key: 'basic', label: '基础装箱', onClick: () => onSolveModeChange('basic') },
      { key: 'pro', label: '专业满载', onClick: () => onSolveModeChange('pro') },
    ],
  }
  const manualMenu = {
    items: [
      {
        key: 'takeover',
        icon: <BranchesOutlined />,
        label: takeoverDisabledReason
          ? `从已有方案接管（${takeoverDisabledReason}）`
          : '从已有方案接管',
        disabled: Boolean(takeoverDisabledReason),
        onClick: onTakeoverPlan,
      },
      {
        key: 'empty',
        icon: <PlusOutlined />,
        label: emptyDisabledReason
          ? `从空柜开始（${emptyDisabledReason}）`
          : '从空柜开始',
        disabled: Boolean(emptyDisabledReason),
        onClick: onStartEmpty,
      },
    ],
  }

  return (
    <div
      className={`wb3 ui-v1${hideCargoRail ? ' wb3--unified' : ''}`}
      data-ws="workbench"
      data-unified={hideCargoRail ? '1' : undefined}
      data-immersive={immersive ? '1' : undefined}
      data-left-collapsed={leftCollapsed ? '1' : undefined}
      data-right-collapsed={rightCollapsed ? '1' : undefined}
      data-testid="sp-product-shell"
    >
      {/* L0 顶部任务头：唯一执行入口 */}
      <header className="ui1__taskbar">
        <div className="ui1__brand">
          <div className="ui1__brand-name">
            <span className="ui1__brand-mark"><ExperimentOutlined /></span>
            <span>智能装箱工作站</span>
          </div>
          <div className="ui1__context" title={CONTEXT_FIELDS(metrics)}>
            {CONTEXT_FIELDS(metrics) || '等待上传箱单'}
          </div>
        </div>

        <div className="ui1__actions">
          <Button.Group>
            <Tooltip title={solveDisabledReason || undefined}>
              <Button
                type="primary"
                data-testid="ui1-run-solve"
                loading={solving}
                disabled={Boolean(solveDisabledReason)}
                onClick={onRunSolve}
              >
                <PlayCircleOutlined /> 运行求解
              </Button>
            </Tooltip>
            <Dropdown menu={solveMenu} trigger={['click']}>
              <Button
                type="primary"
                data-testid="ui1-solve-mode"
                icon={<DownOutlined />}
                aria-label="选择求解档位"
              >
                {solveMode === 'pro' ? '专业满载' : '基础'}
              </Button>
            </Dropdown>
          </Button.Group>

          {manualActive ? (
            <Button data-testid="ui1-exit-manual" onClick={onExitManual}>退出人工调整</Button>
          ) : (
            <Dropdown menu={manualMenu} trigger={['click']}>
              <Button data-testid="ui1-manual-adjust" icon={<BranchesOutlined />}>
                人工调整 <DownOutlined />
              </Button>
            </Dropdown>
          )}

          <Button data-testid="ui1-report-delivery" icon={<FileTextOutlined />} onClick={onOpenReport}>
            报告与交付
          </Button>
        </div>

        <div className="ui1__tools">
          <span className="wb3__mode-tag ui1__mode-tag" data-testid="sp-mode-tag">{modeLabel}</span>
          <Button size="small" type="text" data-testid="ui1-tool-library"
            icon={<AppstoreOutlined />} onClick={onOpenLibrary}>货物类型库</Button>
          {onNavigate && (
            <>
              <Button size="small" type="text" data-testid="ui1-tool-rules"
                onClick={() => onNavigate('customer-rules')}>规则中心</Button>
              <Button size="small" type="text" data-testid="ui1-tool-hybrid"
                onClick={() => onNavigate('hybrid-lab')}>Hybrid 实验</Button>
              <Button size="small" type="text" data-testid="ui1-tool-history"
                icon={<HistoryOutlined />} onClick={() => onNavigate('history')}>历史方案</Button>
              <Button size="small" type="text" data-testid="ui1-tool-import"
                onClick={() => onNavigate('excel')}>资料导入</Button>
            </>
          )}
          <Button size="small" type="text" data-testid="ui1-tool-left-rail"
            onClick={() => onLeftCollapsedChange(!leftCollapsed)}>
            {leftCollapsed ? '展开左栏' : '收起左栏'}
          </Button>
          <Button size="small" type="text" data-testid="ui1-tool-right-rail"
            onClick={() => onRightCollapsedChange(!rightCollapsed)}>
            {rightCollapsed ? '展开右栏' : '收起右栏'}
          </Button>
          <Tooltip title={immersive ? '退出沉浸式工作模式' : '进入沉浸式工作模式：三维画布获得最大面积'}>
            <Button
              size="small"
              data-testid="sp-immersive-toggle"
              className={`wb3__immersive sp-product__immersive ui1__immersive${immersive ? ' wb3__immersive--on sp-product__immersive--on' : ''}`}
              icon={immersive ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
              onClick={() => onImmersiveChange(!immersive)}
            >
              {immersive ? '退出沉浸' : '沉浸模式'}
            </Button>
          </Tooltip>
        </div>
      </header>

      {/* L1 顶部常驻指标栏：交付资格与 Validator 状态严格独立，不自创三态 */}
      <section className="ui1__metrics" data-testid="ui1-metrics-bar">
        <div className="ui1__metric ui1__metric--primary" data-testid="ui1-metric-delivery">
          <div className="ui1__metric-label">交付资格 <span className="ui1__metric-source">delivery_eligible</span></div>
          <div className="ui1__metric-value">
            <span className={`ui1__pill ui1__pill--${deliveryTone}`}>{deliveryText}</span>
          </div>
          <button type="button" className="ui1__metric-sub ui1__metric-link" onClick={onOpenInspection}>
            Validator: <span className={`ui1__validator--${vTone}`}>{validatorText}</span>
          </button>
        </div>
        <div className="ui1__metric" data-testid="ui1-metric-load">
          <div className="ui1__metric-label">装载完成度</div>
          <div className="ui1__metric-value ui1__num">
            {metrics.placedCount ?? '—'} / {metrics.totalCount ?? '—'} 件
          </div>
          <button type="button" className="ui1__metric-sub ui1__metric-link" onClick={onOpenIssues}>
            未装 {metrics.unplacedCount ?? '—'} 件 · 查看详情
          </button>
        </div>
        <div className="ui1__metric" data-testid="ui1-metric-floor">
          <div className="ui1__metric-label">地坪利用率 <span className="ui1__metric-source">floor_utilization</span></div>
          <div className="ui1__metric-value ui1__num">
            {formatPct(metrics.floorUtilizationPct)}
            {metrics.floorSaturationBasis && <span className="ui1__saturation">地坪饱和</span>}
          </div>
          <div className="ui1__metric-sub" title={metrics.floorSaturationBasis ?? undefined}>
            {metrics.floorSaturationBasis ?? (metrics.floorDiagnosisMessage || '无权威饱和诊断')}
          </div>
        </div>
        <div className="ui1__metric" data-testid="ui1-metric-weight">
          <div className="ui1__metric-label">重量利用率</div>
          <div className="ui1__metric-value ui1__num">
            {formatNum(metrics.placedWeightKg)} / {formatNum(metrics.payloadLimitKg)} kg
          </div>
          <div className="ui1__metric-sub">权威装载重 / 柜型允许载重</div>
        </div>
        <div className="ui1__metric ui1__metric--secondary" data-testid="ui1-metric-secondary">
          <div className="ui1__metric-label">次级解释</div>
          <div className="ui1__metric-value ui1__num">{formatNum(metrics.volumeM3, 2)} m³</div>
          <button type="button" className="ui1__metric-sub ui1__metric-link" onClick={onOpenInspection}>
            体积率 {formatPct(metrics.volumeUtilizationPct)} · 空间诊断
          </button>
        </div>
      </section>

      {notices && <div className="ui1__notices">{notices}</div>}

      {/* L2 三栏网格：DOM 归属沿用 .wb3__grid / .wb3-main__frame，保留拖拽与 Portal 插槽 */}
      <div className="wb3__grid ui1__grid" data-testid="wb3-workbench-grid">
        {!hideCargoRail && (
          <>
            <aside className="wb3__cargo ui1__cargo" data-wb-rail="cargo" data-testid="wb3-cargo-rail">
              {leftCollapsed ? (
                <button type="button" className="ui1__rail-strip-btn" onClick={() => onLeftCollapsedChange(false)}>
                  展开货物栏
                </button>
              ) : cargoRail}
            </aside>
            <div
              className="wb3-splitter wb3-splitter--left"
              data-testid="wb3-splitter-left"
              role="separator"
              aria-orientation="vertical"
              aria-label="调整货物栏宽度"
              title="拖拽调整货物栏宽度，双击复位"
              onPointerDown={(e) => startRailResize(e, 'left')}
              onDoubleClick={(e) => resetRail(e, 'left')}
            />
          </>
        )}
        <div className="wb3__main ui1__main" data-wb-rail="main" data-testid="wb3-main-rail">
          {children}
        </div>
      </div>

      <Drawer title="方案检查" placement="right" width={520} open={inspectionOpen}
        onClose={onInspectionClose} destroyOnClose={false} data-testid="ui1-inspection-drawer">
        {inspectionDrawer}
      </Drawer>
      <Drawer title="问题详情" placement="right" width={480} open={issuesOpen}
        onClose={onIssuesClose} destroyOnClose={false} data-testid="ui1-issues-drawer">
        {issuesDrawer}
      </Drawer>
      {reportModal}
    </div>
  )
}

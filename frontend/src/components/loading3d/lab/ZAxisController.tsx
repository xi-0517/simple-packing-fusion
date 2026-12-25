/**
 * Gate M1-A · 独立高度控制器（电脑端）。
 *
 * 存在的理由：`axisDragDelta('z')` 是投影法，相机越接近沿着 Z 轴看，Z 在屏幕上
 * 的投影越短，直到退化成一个点——那时拖动手柄要么完全不动，要么一碰就飞。
 * 这不是 bug，是几何事实。所以 Z 轴必须有一个**与相机无关**的入口，而不是
 * 逼用户先把镜头转到合适角度。
 *
 * 三条边界（刻意如此）：
 *   1. 本组件不算合法性：滑块/步进/数值都只产出"目标业务 Z"，交给调用方的
 *      moveWithConstraints + checkPose 裁决；
 *   2. 滑块上限是**物理包络**，不是"这个高度能放"——被挡住时显示实际可达值；
 *   3. 长按只累计**一个**目标值（base + n×step），不产生 n 次独立事务。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Input, Segmented, Slider, Tag, Tooltip } from 'antd'
import {
  Z_STEPS_MM, ceilingGapText, clampZ, describeZBlock, heightGaugeModel, parseHeightInput,
  type GaugeMark, type ZBlock, type ZStepMm,
} from './zAxis'

export type ZStatusView = {
  /** 触发来源（'Q 降低' / '高度滑块' / …），只用于说明这次是谁改的。 */
  source: string
  fromZ: number
  requestedZ: number
  allowedZ: number
  block: ZBlock | null
}

type Props = {
  /** 当前真实（已提交或预览中的）业务 Z。 */
  currentZ: number
  /** 物理包络（几何上不穿柜底/柜顶），不是合法高度集合。 */
  range: { min: number; max: number }
  step: ZStepMm
  onStepChange: (step: ZStepMm) => void
  /** 相对位移入口：电脑端已有抓取态走 shiftHeight。 */
  onNudge: (dz: number, label: string) => void
  /** 绝对高度入口：滑块 / 数值 / 长按累计都走这里，保证同一预检。 */
  onSetAbsolute: (z: number, label: string) => void
  status: ZStatusView | null
  /** 已落位货物：调整先预览，需确认才提交（一次撤销）。 */
  pending?: boolean
  onCommit?: () => void
  onCancel?: () => void
  /** 被货物挡住时提供"改试智能搬运"的入口（只在可用时传）。 */
  onSmartLift?: () => void
  disabled?: boolean
  /** 暂存区：按层跳，不适用柜内包络与毫米滑块。 */
  staging?: boolean
  hint?: string
  /** 柜内净高（mm）：高度尺的刻度基准。 */
  interiorHeightMm?: number
  /** 货物真实高度（mm）：顶面 = 底面 + 这个值，不能用别的数凑。 */
  boxHeightMm?: number
}

const REPEAT_DELAY_MS = 320
const REPEAT_INTERVAL_MS = 90

export default function ZAxisController({
  currentZ, range, step, onStepChange, onNudge, onSetAbsolute,
  status, pending, onCommit, onCancel, onSmartLift, disabled, staging, hint,
  interiorHeightMm, boxHeightMm,
}: Props) {
  const [raw, setRaw] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const holdRef = useRef<{
    timer: ReturnType<typeof setTimeout> | null
    interval: ReturnType<typeof setInterval> | null
    base: number
    accum: number
    dir: 1 | -1
  } | null>(null)

  const stopHold = useCallback(() => {
    const h = holdRef.current
    if (!h) return
    if (h.timer) clearTimeout(h.timer)
    if (h.interval) clearInterval(h.interval)
    holdRef.current = null
  }, [])

  useEffect(() => stopHold, [stopHold])

  const tick = useCallback((dir: 1 | -1) => {
    const h = holdRef.current
    if (!h) return
    h.accum += dir * step
    // 目标值**不夹进**几何包络：夹了就等于替内核决定"到顶了"，于是越顶
    // 永远报不出 TOP，用户只会看到"我点了没反应"。原始请求交给
    // moveWithConstraints 裁决，它会把实际可达值算出来并标明撞的是柜顶。
    const target = h.base + h.accum
    if (Math.abs(target - (h.base + h.accum - dir * step)) < 0.5) return
    onSetAbsolute(target, `高度${dir > 0 ? '上升' : '下降'} ${step}mm`)
  }, [onSetAbsolute, step])

  const startHold = useCallback((dir: 1 | -1) => {
    stopHold()
    holdRef.current = { timer: null, interval: null, base: currentZ, accum: 0, dir }
    // 单击立即生效一次（不必等长按延时）；随后由 timer 进入连续。
    // 同样不夹包络：越顶要由内核报告 TOP，而不是在 UI 层被悄悄吞掉。
    onSetAbsolute(currentZ + dir * step,
      `高度${dir > 0 ? '上升' : '下降'} ${step}mm`)
    holdRef.current.accum = dir * step
    holdRef.current.timer = setTimeout(() => {
      const h = holdRef.current
      if (!h) return
      h.interval = setInterval(() => tick(dir), REPEAT_INTERVAL_MS)
    }, REPEAT_DELAY_MS)
  }, [currentZ, onSetAbsolute, step, stopHold, tick])

  const submitRaw = useCallback(() => {
    const r = parseHeightInput(raw, range.max, range.min)
    if (!r.ok) { setErr(r.message); return false }
    setErr(null)
    onSetAbsolute(r.value, 'Z 数值输入')
    // 提交成功后必须清空：输入框里留着旧字符串时，点任何按钮都会触发 blur →
    // 又一次 "提交同一个值"。那一次 dz=0，会把刚刚产生的碰撞结论
    //（例如"已到柜顶"）覆盖成 block=null，用户看到的是"我点了 +10 却什么都没发生"。
    setRaw('')
    return true
  }, [onSetAbsolute, range.max, range.min, raw])

  const displayZ = Math.round(clampZ(currentZ, range))
  const view = status ? describeZBlock(status.block, status.requestedZ, status.allowedZ) : null
  const blocked = !!status && !!status.block
  const shortfall = status ? Math.round(Math.abs(status.requestedZ - status.allowedZ)) : 0
  /**
   * 高度尺模型：柜内净高为刻度基准，底面/顶面分开画。
   * 只在柜内给得出净高与货高时才有意义；暂存区走下面的早退分支。
   */
  const gauge = interiorHeightMm && interiorHeightMm > 0
    ? heightGaugeModel({
      interiorHeightMm,
      boxHeightMm: boxHeightMm ?? 0,
      bottomMm: displayZ,
      requestedZ: status?.requestedZ ?? null,
      allowedZ: status?.allowedZ ?? null,
    })
    : null

  if (staging) {
    return (
      <div data-testid="lab-z-controller" data-staging="1"
        style={{ padding: 8, border: '1px solid #e2e8f0', borderRadius: 6, fontSize: 12 }}>
        <div style={{ fontWeight: 600, marginBottom: 4 }}>高度控制（暂存区）</div>
        <div style={{ color: '#64748b', lineHeight: 1.7 }}>
          暂存区按层叠放：Q / E 或下方按钮逐层升降，每一步都落在某个顶面上。
          柜内毫米级滑块与绝对高度只在柜内可用。
        </div>
        <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
          <Button size="small" data-testid="lab-z-up"
            onClick={() => onNudge(1, '暂存区上移一层')}>▲ 上一层</Button>
          <Button size="small" data-testid="lab-z-down"
            onClick={() => onNudge(-1, '暂存区下移一层')}>▼ 下一层</Button>
        </div>
        <div style={{ fontSize: 10, color: '#94a3b8', marginTop: 4 }}>
          当前 Z {Math.round(currentZ)} mm · 局部坐标
        </div>
      </div>
    )
  }

  return (
    <div data-testid="lab-z-controller"
      data-z={displayZ} data-z-min={Math.round(range.min)} data-z-max={Math.round(range.max)}
      data-z-blocked={blocked ? (status?.block?.limit ?? 'CARGO') : ''}
      data-z-block-by={status?.block?.byId ?? ''}
      data-z-requested={status ? Math.round(status.requestedZ) : ''}
      data-z-allowed={status ? Math.round(status.allowedZ) : ''}
      style={{ padding: 8, border: '1px solid #dbeafe', borderRadius: 6,
        background: '#f8fbff', fontSize: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
        <span style={{ fontWeight: 600 }}>高度控制</span>
        <Tag color="blue" style={{ marginInlineEnd: 0 }}>业务 Z</Tag>
        {pending && <Tag color="gold" style={{ marginInlineEnd: 0 }}>预览未提交</Tag>}
        {disabled && <Tag style={{ marginInlineEnd: 0 }}>不可用</Tag>}
      </div>

      {/* 高度固定：读数从 1 行变 3 行时若让容器自然长高，下面的 ▲/▼ 会被
          往下推，指针就"离开"了按钮 → 长按被自己的布局变化打断。 */}
      <div data-testid="lab-z-readout"
        style={{ color: '#334155', lineHeight: 1.7, minHeight: 52 }}>
        <div>当前 Z <b>{displayZ}</b> mm</div>
        {status && (
          <>
            <div>目标 Z {Math.round(status.requestedZ)} mm
              {' '}· 实际可达 <b>{Math.round(status.allowedZ)}</b> mm
              {' '}· Δ {status.allowedZ - status.fromZ >= 0 ? '+' : ''}
              {Math.round(status.allowedZ - status.fromZ)} mm</div>
            <div style={{ fontSize: 10, color: '#94a3b8' }}>来源：{status.source}</div>
          </>
        )}
      </div>

      {gauge && <HeightGauge model={gauge} blocked={blocked} limit={status?.block?.limit ?? null} />}

      <div style={{ display: 'flex', alignItems: 'center', gap: 6, margin: '6px 0' }}>
        <Button size="small" type="primary" ghost disabled={disabled}
          data-testid="lab-z-up"
          onPointerDown={(e) => {
            e.preventDefault()
            // 捕获指针：长按期间即使布局微动、指针越过按钮边界，也继续算同一次
            // 按压；只有抬起/系统取消才结束。否则"越界即停"会把长按切成一步。
            try { (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId) } catch { /* ignore */ }
            startHold(1)
          }}
          onPointerUp={stopHold} onPointerCancel={stopHold} onLostPointerCapture={stopHold}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') onNudge(step, 'Z 上升') }}
        >▲ +{step}</Button>
        <Button size="small" type="primary" ghost disabled={disabled}
          data-testid="lab-z-down"
          onPointerDown={(e) => {
            e.preventDefault()
            try { (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId) } catch { /* ignore */ }
            startHold(-1)
          }}
          onPointerUp={stopHold} onPointerCancel={stopHold} onLostPointerCapture={stopHold}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') onNudge(-step, 'Z 下降') }}
        >▼ −{step}</Button>
        <Segmented size="small" data-testid="lab-z-steps"
          value={step} options={Z_STEPS_MM.map((s) => ({ label: `${s}`, value: s }))}
          onChange={(v) => onStepChange(Number(v) as ZStepMm)} />
        <span style={{ fontSize: 10, color: '#94a3b8' }}>mm 步长</span>
      </div>

      <Slider data-testid="lab-z-slider" min={range.min} max={range.max} step={1}
        value={displayZ} disabled={disabled}
        tooltip={{ formatter: (v) => `${v} mm` }}
        onChange={(v) => onSetAbsolute(Number(v), '高度滑块')}
        style={{ margin: '2px 4px 6px' }} />

      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <Input size="small" data-testid="lab-z-abs-input" value={raw} disabled={disabled}
          placeholder={`绝对高度 ${displayZ}`} style={{ width: 120 }}
          status={err ? 'error' : undefined}
          onChange={(e) => { setRaw(e.target.value); if (err) setErr(null) }}
          onPressEnter={submitRaw}
          onBlur={() => {
            if (!raw.trim()) return
            // 值没变就不重复提交：重复提交（dz=0）会把上一步的碰撞结论冲掉。
            const r = parseHeightInput(raw, range.max, range.min)
            if (r.ok && Math.abs(r.value - displayZ) < 0.5) { setRaw(''); return }
            submitRaw()
          }} />
        <span style={{ fontSize: 10, color: '#94a3b8' }}>mm · Enter 提交</span>
        {pending && (
          <>
            <Button size="small" type="primary" data-testid="lab-z-commit"
              onClick={() => { if (onCommit) onCommit() }}>确认</Button>
            <Button size="small" data-testid="lab-z-cancel"
              onClick={() => { setRaw(''); setErr(null); if (onCancel) onCancel() }}>取消</Button>
          </>
        )}
      </div>
      {err && (
        <div data-testid="lab-z-abs-error" style={{ color: '#b91c1c', fontSize: 11, marginTop: 3 }}>
          {err}
        </div>
      )}

      {view && (
        <div data-testid="lab-z-verdict"
          data-limit={view.limit ?? ''} data-can-lift={view.canSmartLift ? '1' : ''}
          style={{ marginTop: 6, color: view.limit ? '#b45309' : '#0f766e', lineHeight: 1.6 }}>
          <div>{view.text}{shortfall > 0 && view.limit ? `（差 ${shortfall} mm）` : ''}</div>
          {view.detail && <div style={{ fontSize: 10, color: '#64748b' }}>{view.detail}</div>}
          {view.canSmartLift && onSmartLift && (
            <Tooltip title="直接抬升被挡时，用智能搬运规划多段绕行路径；需你确认后才提交">
              <Button size="small" data-testid="lab-z-smart-lift"
                style={{ marginTop: 4 }} onClick={onSmartLift}>
                改用智能搬运
              </Button>
            </Tooltip>
          )}
        </div>
      )}
      {hint && (
        <div style={{ fontSize: 10, color: '#94a3b8', marginTop: 4 }}>{hint}</div>
      )}
    </div>
  )
}

const TONE_COLOR: Record<GaugeMark['tone'], string> = {
  top: '#94a3b8',
  limit: '#f59e0b',
  request: '#2563eb',
  allowed: '#16a34a',
  face: '#0f766e',
  current: '#dc2626',
}

/**
 * 屏幕空间高度尺。
 *
 * 与相机角度**完全无关**：它就是一条从柜底到柜顶的竖直刻度，用真实的
 * `interiorHeightMm / boxHeightMm / Z` 计算位置，不读任何 Three.js 状态。
 * 这样即使 Z 手柄在某个视角下退化，用户仍有一把"看得懂的尺子"。
 *
 * 画出的每一层都有 `data-gauge` / `data-mm` / `data-at`，E2E 可以直接核数值，
 * 不必靠截图猜。
 */
function HeightGauge({ model, blocked, limit }: {
  model: ReturnType<typeof heightGaugeModel>
  blocked: boolean
  limit: 'TOP' | 'BOTTOM' | 'CARGO' | null
}) {
  const H = 176
  // 货物占据区间（底面 → 顶面）：用色块，不是示意，两端都是真值
  const band = model.interiorMm > 0
    ? { bottom: (model.bottomMm / model.interiorMm) * 100, top: (model.topFaceMm / model.interiorMm) * 100 }
    : { bottom: 0, top: 0 }
  return (
    <div data-testid="lab-z-gauge" data-interior-mm={model.interiorMm}
      data-box-mm={model.boxMm} data-top-face-mm={model.topFaceMm}
      data-ceiling-gap-mm={model.ceilingGapMm}
      style={{ display: 'flex', gap: 8, margin: '4px 0 6px' }}>
      <div style={{ position: 'relative', width: 132, height: H, flex: '0 0 auto',
        border: '1px solid #cbd5e1', borderRadius: 4, background: '#fff' }}>
        {/* 货物占位色块：底面→顶面 */}
        <div data-testid="lab-z-gauge-band" style={{
          position: 'absolute', left: 0, right: 0,
          bottom: `${Math.min(100, Math.max(0, band.bottom))}%`,
          height: `${Math.max(0, Math.min(100, band.top) - Math.min(100, Math.max(0, band.bottom)))}%`,
          background: '#fee2e2', borderTop: '1px dashed #f87171', borderBottom: '1px solid #dc2626',
        }} />
        {model.marks.map((m) => {
          const dash = m.tone === 'request' ? 'dashed' : m.tone === 'limit' ? 'dotted' : 'solid'
          const width = m.tone === 'current' ? 2 : 1
          return (
            <div key={m.key} data-gauge={m.key} data-mm={m.mm} data-at={m.at.toFixed(4)}
              title={`${m.label} mm`}
              style={{
                position: 'absolute', left: 0, right: 0,
                bottom: `calc(${m.at * 100}% - ${width / 2}px)`,
                borderTop: `${width}px ${dash} ${TONE_COLOR[m.tone]}`,
                opacity: m.clamped ? 0.45 : 1,
              }} />
          )
        })}
      </div>
      <div style={{ fontSize: 10, lineHeight: 1.65, color: '#475569', minWidth: 0 }}>
        <div>净高 <b>{model.interiorMm}</b> · 货高 <b>{model.boxMm}</b></div>
        <div>底面 <b style={{ color: TONE_COLOR.current }}>{model.bottomMm}</b>
          {' '}/ 顶面 <b style={{ color: TONE_COLOR.face }}>{model.topFaceMm}</b></div>
        <div data-testid="lab-z-gauge-gap"
          style={{ color: model.ceilingGapMm < 0 ? '#b91c1c' : '#475569' }}>
          {ceilingGapText(model.ceilingGapMm)}
        </div>
        <div>几何上限 <b style={{ color: TONE_COLOR.limit }}>{Math.max(0, model.interiorMm - model.boxMm)}</b></div>
        {blocked && (
          <div data-testid="lab-z-gauge-block" style={{ color: '#b45309' }}>
            受阻：{limit === 'TOP' ? '柜顶' : limit === 'BOTTOM' ? '柜底/承载面' : limit === 'CARGO' ? '其它货物' : '未识别'}
          </div>
        )}
      </div>
    </div>
  )
}

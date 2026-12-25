/**
 * Composite Loading Unit — interactive 3D viewport (Three.js).
 *
 * Motion rules (P3-V):
 * - one engine instance per mount; prop/state/motion updates never rebuild it;
 * - all animations (hover lift, selection pulse, transform/rotate tweens,
 *   gravity drop) only animate the render layer.  Authoritative coordinates
 *   come from the server response via props; a drag is restored to the
 *   canonical position on pointerup and only changes after the server returns
 *   a preview/commit state.
 */
import { useEffect, useRef, useState } from 'react'
import * as THREE from 'three'
import {
  createTween, motionProbe, reducedMotionActive, type MotionFeedbackState, type TweenHandle,
} from '../../design/motion'
import type { CompositeEnvelopeView, CompositeMemberView } from '../../api/composite'

interface Props {
  compositeId: string | null
  members: CompositeMemberView[]
  envelope: CompositeEnvelopeView | null
  selectedId: string | null
  motionState: MotionFeedbackState
  onSelect: (id: string | null) => void
  onDragEnd?: (dx: number, dy: number) => void
  height?: number
}

const PALETTE = [0x4b8bf5, 0x34c38f, 0xf0a33c, 0xb37bf0, 0xe46a6a, 0x3fb8c9, 0xd98f4f, 0x7a8cf0]

function footprintOf(m: CompositeMemberView): { fx: number; fy: number; rotated: boolean } {
  const rot = ((Number(m.rotation) || 0) % 360 + 360) % 360
  const rotated = rot === 90 || rot === 270
  return rotated
    ? { fx: Number(m.width_mm) || 0, fy: Number(m.length_mm) || 0, rotated }
    : { fx: Number(m.length_mm) || 0, fy: Number(m.width_mm) || 0, rotated }
}

function worldOf(m: CompositeMemberView, origin: { x: number; y: number; z: number }) {
  if (m.world) return m.world
  return {
    x: origin.x + (m.local?.x || 0),
    y: origin.y + (m.local?.y || 0),
    z: origin.z + (m.local?.z || 0),
  }
}

type DragSession = {
  cargoId: string
  planeY: number
  start: THREE.Vector3
  last: THREE.Vector3
  mesh: THREE.Mesh<THREE.BoxGeometry, THREE.MeshStandardMaterial>
  meshStart: THREE.Vector3
  moved: boolean
}

class CompositeSceneEngine {
  readonly canvas: HTMLCanvasElement
  private host: HTMLDivElement
  private renderer: THREE.WebGLRenderer
  private scene: THREE.Scene
  private camera: THREE.PerspectiveCamera
  private cargoGroup: THREE.Group
  private containerGroup: THREE.Group
  private floorGroup: THREE.Group
  private meshes = new Map<string, THREE.Mesh<THREE.BoxGeometry, THREE.MeshStandardMaterial>>()
  private highlights = new Map<string, TweenHandle>()
  private transformTweens = new Map<string, TweenHandle>()
  private raycaster = new THREE.Raycaster()
  private ndc = new THREE.Vector2()
  private resizeObserver: ResizeObserver | null = null
  private raf = 0
  private disposed = false
  private hasData = false
  private containerSignature = ''
  private drag: DragSession | null = null
  private orbit: {
    pointerId: number; lastX: number; lastY: number; theta: number; phi: number; radius: number
    target: THREE.Vector3
  } | null = null
  private selectedId: string | null = null
  private hoveredId: string | null = null
  private handleHover: (id: string | null) => void
  private handleSelect: (id: string | null) => void
  private handleDragEnd: (dx: number, dy: number) => void

  constructor(
    host: HTMLDivElement,
    handlers: {
      onHover: (id: string | null) => void
      onSelect: (id: string | null) => void
      onDragEnd: (dx: number, dy: number) => void
    },
  ) {
    this.host = host
    this.handleHover = handlers.onHover
    this.handleSelect = handlers.onSelect
    this.handleDragEnd = handlers.onDragEnd

    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true })
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    this.renderer.setClearColor(0x000000, 0)
    this.canvas = this.renderer.domElement
    this.canvas.dataset.testid = 'composite-canvas'
    this.canvas.style.display = 'block'
    this.canvas.style.width = '100%'
    this.canvas.style.height = '100%'
    this.canvas.style.touchAction = 'none'
    this.host.appendChild(this.canvas)

    this.scene = new THREE.Scene()
    this.camera = new THREE.PerspectiveCamera(45, 1, 1, 50000)
    const hemi = new THREE.HemisphereLight(0xffffff, 0x8fa4bf, 1.1)
    this.scene.add(hemi)
    const dir = new THREE.DirectionalLight(0xffffff, 1.1)
    dir.position.set(2400, 4200, 2800)
    this.scene.add(dir)
    const dir2 = new THREE.DirectionalLight(0xdfe9ff, 0.45)
    dir2.position.set(-2600, 1800, -1800)
    this.scene.add(dir2)

    this.floorGroup = new THREE.Group()
    this.containerGroup = new THREE.Group()
    this.cargoGroup = new THREE.Group()
    this.scene.add(this.floorGroup)
    this.scene.add(this.containerGroup)
    this.scene.add(this.cargoGroup)

    this.resize()
    this.resizeObserver = typeof ResizeObserver !== 'undefined'
      ? new ResizeObserver(() => this.resize()) : null
    if (this.resizeObserver) this.resizeObserver.observe(host)

    this.canvas.addEventListener('pointermove', this.onPointerMove)
    this.canvas.addEventListener('pointerdown', this.onPointerDown)
    this.canvas.addEventListener('pointerup', this.onPointerUp)
    this.canvas.addEventListener('pointerleave', this.onPointerLeave)
    this.canvas.addEventListener('wheel', this.onWheel, { passive: false })
    this.canvas.addEventListener('contextmenu', this.preventContext)

    motionProbe.recordEngineInit('composite-scene')
    this.loop()
  }

  private preventContext = (ev: Event) => { ev.preventDefault() }

  private resize(): void {
    const rect = this.host.getBoundingClientRect()
    const width = Math.max(240, Math.floor(rect.width || 640))
    const height = Math.max(220, Math.floor(rect.height || 360))
    this.renderer.setSize(width, height, false)
    this.camera.aspect = width / height
    this.camera.updateProjectionMatrix()
  }

  private loop = (): void => {
    if (this.disposed) return
    this.raf = requestAnimationFrame(this.loop)
    this.renderer.render(this.scene, this.camera)
  }

  private pointFromEvent(ev: PointerEvent | WheelEvent): { x: number; y: number } {
    const rect = this.canvas.getBoundingClientRect()
    const x = ((ev.clientX - rect.left) / Math.max(rect.width, 1)) * 2 - 1
    const y = -(((ev.clientY - rect.top) / Math.max(rect.height, 1)) * 2 - 1)
    this.ndc.set(x, y)
    this.raycaster.setFromCamera(this.ndc, this.camera)
    return { x, y }
  }

  private pick(): { id: string; mesh: THREE.Mesh<THREE.BoxGeometry, THREE.MeshStandardMaterial>; distance: number } | null {
    const list = Array.from(this.meshes.values())
    if (!list.length) return null
    const hits = this.raycaster.intersectObjects(list, false)
    if (!hits.length) return null
    const hit = hits[0]
    const mesh = hit.object as THREE.Mesh<THREE.BoxGeometry, THREE.MeshStandardMaterial>
    const id = String(mesh.userData.cargo_id || '')
    if (!id) return null
    const center = new THREE.Vector3()
    mesh.getWorldPosition(center)
    return { id, mesh, distance: this.camera.position.distanceTo(center) }
  }

  private planePoint(planeY: number, ev: PointerEvent): THREE.Vector3 | null {
    this.pointFromEvent(ev)
    const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), -planeY)
    const point = new THREE.Vector3()
    const ok = this.raycaster.ray.intersectPlane(plane, point)
    return ok ? point : null
  }

  private onPointerMove = (ev: PointerEvent): void => {
    if (this.disposed) return
    if (this.drag) {
      const point = this.planePoint(this.drag.planeY, ev)
      if (!point) return
      this.drag.last = point
      const dx = point.x - this.drag.start.x
      const dz = point.z - this.drag.start.z
      if (Math.abs(dx) + Math.abs(dz) > 1) this.drag.moved = true
      const mesh = this.drag.mesh
      mesh.position.x = this.drag.meshStart.x + dx
      mesh.position.z = this.drag.meshStart.z + dz
      return
    }
    if (this.orbit) {
      const dx = ev.clientX - this.orbit.lastX
      const dy = ev.clientY - this.orbit.lastY
      this.orbit.lastX = ev.clientX
      this.orbit.lastY = ev.clientY
      this.orbit.theta -= dx * 0.006
      this.orbit.phi = Math.min(1.45, Math.max(0.15, this.orbit.phi - dy * 0.005))
      this.applyOrbit()
      return
    }
    const picked = (this.pointFromEvent(ev), this.pick())
    const hovered = picked ? picked.id : null
    if (hovered !== this.hoveredId) {
      this.hoveredId = hovered
      this.canvas.style.cursor = hovered ? 'grab' : 'default'
      if (hovered) motionProbe.recordInteraction('hover')
      this.applyHighlight()
      this.handleHover(hovered)
    }
  }

  private onPointerDown = (ev: PointerEvent): void => {
    if (this.disposed) return
    if (ev.button !== 0) {
      ev.preventDefault()
      this.orbit = {
        pointerId: ev.pointerId, lastX: ev.clientX, lastY: ev.clientY,
        theta: this.orbitState.theta, phi: this.orbitState.phi, radius: this.orbitState.radius,
        target: this.orbitState.target.clone(),
      }
      return
    }
    const picked = (this.pointFromEvent(ev), this.pick())
    if (!picked) {
      this.selectedId = null
      this.applyHighlight()
      this.handleSelect(null)
      return
    }
    this.selectedId = picked.id
    motionProbe.recordInteraction('select')
    this.applyHighlight()
    this.handleSelect(picked.id)
    const planePoint = this.planePoint(picked.mesh.position.y, ev)
    if (!planePoint) return
    this.canvas.style.cursor = 'grabbing'
    this.drag = {
      cargoId: picked.id, planeY: picked.mesh.position.y,
      start: planePoint.clone(), last: planePoint.clone(),
      mesh: picked.mesh, meshStart: picked.mesh.position.clone(), moved: false,
    }
    motionProbe.recordInteraction('drag-start')
  }

  private onPointerUp = (ev: PointerEvent): void => {
    if (this.disposed) return
    if (this.orbit) {
      this.orbit = null
      return
    }
    const drag = this.drag
    if (!drag) return
    this.drag = null
    this.canvas.style.cursor = this.hoveredId ? 'grab' : 'default'
    // Restore canonical render position first; the page will send a preview
    // operation and the authoritative props update will animate to the new state.
    drag.mesh.position.copy(drag.meshStart)
    motionProbe.recordInteraction('drag-end')
    if (!drag.moved) return
    const dxMm = Math.round(drag.last.x - drag.start.x)
    const dyMm = Math.round(drag.last.z - drag.start.z)
    if (dxMm === 0 && dyMm === 0) return
    if (Math.abs(dxMm) > 4000 || Math.abs(dyMm) > 4000) return
    this.handleDragEnd(dxMm, dyMm)
  }

  private onPointerLeave = (): void => {
    if (this.drag) return
    if (this.hoveredId !== null) {
      this.hoveredId = null
      this.canvas.style.cursor = 'default'
      this.applyHighlight()
      this.handleHover(null)
    }
  }

  private onWheel = (ev: WheelEvent): void => {
    ev.preventDefault()
    const st = this.orbitState
    st.radius = Math.min(30000, Math.max(400, st.radius * (ev.deltaY > 0 ? 1.08 : 0.92)))
    this.orbitState = st
    this.applyOrbit()
  }

  // --- camera orbit state -------------------------------------------------
  private orbitState = {
    theta: -0.75, phi: 0.95, radius: 3600,
    target: new THREE.Vector3(0, 0, 0),
  }

  private applyOrbit(): void {
    const { theta, phi, radius, target } = this.orbitState
    const x = target.x + radius * Math.sin(phi) * Math.sin(theta)
    const y = target.y + radius * Math.cos(phi)
    const z = target.z + radius * Math.sin(phi) * Math.cos(theta)
    const minY = 40
    this.camera.position.set(x, Math.max(minY, y), z)
    this.camera.lookAt(target)
  }

  private frameEnvelope(envelope: CompositeEnvelopeView | null): void {
    const L = Math.max(400, Number(envelope?.length_mm) || 1200)
    const W = Math.max(400, Number(envelope?.width_mm) || 1000)
    const H = Math.max(200, Number(envelope?.height_mm) || 800)
    const o = envelope?.origin || { x: 0, y: 0, z: 0 }
    // Three.js axes: x = length, y = height (up), z = width (depth).
    const center = new THREE.Vector3(o.x + L / 2, o.z + H / 2, o.y + W / 2)
    const radius = Math.sqrt(L * L + W * W + H * H)
    this.orbitState = {
      theta: -0.75, phi: 0.95, radius: radius * 1.25, target: center,
    }
    this.applyOrbit()
  }

  // --- data update --------------------------------------------------------
  setData(members: CompositeMemberView[], envelope: CompositeEnvelopeView | null, motionState: MotionFeedbackState): void {
    if (this.disposed) return
    const isFirst = !this.hasData
    if (isFirst || !this.containerSignature) this.frameEnvelope(envelope)
    this.updateContainer(envelope)
    const origin = envelope?.origin || { x: 0, y: 0, z: 0 }
    const reduced = reducedMotionActive()
    const animate = !isFirst && !reduced
    const seen = new Set<string>()
    members.forEach((m, idx) => {
      const { fx, fy } = footprintOf(m)
      const world = worldOf(m, origin)
      const height = Math.max(1, Number(m.height_mm) || 1)
      // Center in three coordinates: x = world.x + fx/2, y(up) = world.z + h/2, z = world.y + fy/2
      const targetPos = new THREE.Vector3(world.x + fx / 2, world.z + height / 2, world.y + fy / 2)
      const targetRotY = -((Number(m.rotation) || 0) * Math.PI) / 180
      const targetSize = { x: Math.max(1, fx), y: height, z: Math.max(1, fy) }
      let mesh = this.meshes.get(m.cargo_id)
      if (!mesh) {
        const geo = new THREE.BoxGeometry(targetSize.x, targetSize.y, targetSize.z)
        const mat = new THREE.MeshStandardMaterial({
          color: PALETTE[idx % PALETTE.length], roughness: 0.55, metalness: 0.08,
          transparent: true, opacity: 0.96, emissiveIntensity: 0,
        })
        mesh = new THREE.Mesh(geo, mat)
        mesh.userData.cargo_id = m.cargo_id
        mesh.position.copy(targetPos)
        mesh.rotation.y = targetRotY
        this.cargoGroup.add(mesh)
        this.meshes.set(m.cargo_id, mesh)
      } else {
        const prev = this.transformTweens.get(m.cargo_id)
        if (prev) { prev.cancel(); this.transformTweens.delete(m.cargo_id) }
        const size = mesh.geometry.parameters
        if (Math.abs((size.width || 0) - targetSize.x) > 0.01
          || Math.abs((size.height || 0) - targetSize.y) > 0.01
          || Math.abs((size.depth || 0) - targetSize.z) > 0.01) {
          mesh.geometry.dispose()
          mesh.geometry = new THREE.BoxGeometry(targetSize.x, targetSize.y, targetSize.z)
        }
        mesh.userData.cargo_id = m.cargo_id
        const from = [mesh.position.x, mesh.position.y, mesh.position.z, mesh.rotation.y]
        const to = [targetPos.x, targetPos.y, targetPos.z, targetRotY]
        const changed = from.some((v, i) => Math.abs(v - to[i]) > 0.01)
        if (changed) {
          if (animate) {
            const kind = motionState === 'gravity' ? 'gravity-drop' : 'transform'
            const duration = motionState === 'gravity' ? 480 : 320
            const handle = createTween({
              kind, from, to, duration,
              easing: motionState === 'gravity' ? 'decelerate' : 'emphasized',
              onUpdate: (v) => {
                if (this.disposed) return
                mesh!.position.set(v[0], v[1], v[2])
                mesh!.rotation.y = v[3]
              },
              onComplete: () => {
                this.transformTweens.delete(m.cargo_id)
              },
            })
            this.transformTweens.set(m.cargo_id, handle)
            motionProbe.recordInteraction(`motion-${kind}`)
          } else {
            mesh.position.copy(targetPos)
            mesh.rotation.y = targetRotY
          }
        }
      }
      seen.add(m.cargo_id)
    })
    for (const [id, mesh] of Array.from(this.meshes.entries())) {
      if (seen.has(id)) continue
      const tween = this.transformTweens.get(id)
      if (tween) { tween.cancel(); this.transformTweens.delete(id) }
      const hl = this.highlights.get(id)
      if (hl) { hl.cancel(); this.highlights.delete(id) }
      this.cargoGroup.remove(mesh)
      mesh.geometry.dispose()
      mesh.material.dispose()
      this.meshes.delete(id)
    }
    this.hasData = true
    this.applyHighlight()
  }

  private updateContainer(envelope: CompositeEnvelopeView | null): void {
    const L = Math.max(400, Number(envelope?.length_mm) || 1200)
    const W = Math.max(400, Number(envelope?.width_mm) || 1000)
    const H = Math.max(200, Number(envelope?.height_mm) || 800)
    const o = envelope?.origin || { x: 0, y: 0, z: 0 }
    const sig = `${L}|${W}|${H}|${o.x}|${o.y}|${o.z}`
    if (sig === this.containerSignature) return
    this.containerSignature = sig
    for (const child of Array.from(this.containerGroup.children)) {
      this.containerGroup.remove(child)
      if (child instanceof THREE.LineSegments) {
        child.geometry.dispose()
        ;(child.material as THREE.Material).dispose()
      }
    }
    const box = new THREE.BoxGeometry(L, H, W)
    const edges = new THREE.EdgesGeometry(box)
    box.dispose()
    const line = new THREE.LineSegments(edges, new THREE.LineBasicMaterial({ color: 0x5b7aa6 }))
    line.position.set(o.x + L / 2, o.z + H / 2, o.y + W / 2)
    this.containerGroup.add(line)

    for (const child of Array.from(this.floorGroup.children)) {
      this.floorGroup.remove(child)
      if (child instanceof THREE.GridHelper) child.dispose()
    }
    const span = Math.max(L, W) * 1.8
    const grid = new THREE.GridHelper(span, 12, 0xaebfd6, 0xd7e1ee)
    grid.position.set(o.x + L / 2, o.z, o.y + W / 2)
    this.floorGroup.add(grid)
  }

  private applyHighlight(): void {
    const reduced = reducedMotionActive()
    for (const [id, mesh] of this.meshes.entries()) {
      const selected = id === this.selectedId
      const hovered = id === this.hoveredId
      const targetScale = selected ? 1.045 : hovered ? 1.025 : 1
      const targetEmissive = selected ? 0.55 : hovered ? 0.32 : 0.0
      const existing = this.highlights.get(id)
      if (existing) { existing.cancel(); this.highlights.delete(id) }
      const fromScale = mesh.scale.x
      const fromEmissive = mesh.material.emissiveIntensity || 0
      const settled = Math.abs(fromScale - targetScale) < 1e-3
        && Math.abs(fromEmissive - targetEmissive) < 1e-3
      // Unchanged boxes must not spawn no-op tweens on every hover/selection
      // change: that churn would add render work without any visible feedback.
      if (reduced || settled) {
        mesh.scale.setScalar(targetScale)
        mesh.material.emissive.setHex(0x246bce)
        mesh.material.emissiveIntensity = targetEmissive
        continue
      }
      const handle = createTween({
        kind: selected ? 'select-pulse' : hovered ? 'hover-lift' : 'hover-release',
        from: [fromScale, fromEmissive], to: [targetScale, targetEmissive],
        duration: selected ? 200 : 120, easing: selected ? 'emphasized' : 'standard',
        onUpdate: (v) => {
          if (this.disposed) return
          mesh.scale.setScalar(v[0])
          mesh.material.emissive.setHex(0x246bce)
          mesh.material.emissiveIntensity = Math.max(0, v[1])
        },
      })
      this.highlights.set(id, handle)
    }
  }

  setHighlight(selectedId: string | null): void {
    if (selectedId === this.selectedId) return
    this.selectedId = selectedId
    this.applyHighlight()
  }

  memberScreenPosition(cargoId: string): { x: number; y: number; width: number; height: number } | null {
    const mesh = this.meshes.get(cargoId)
    if (!mesh) return null
    const world = new THREE.Vector3()
    mesh.getWorldPosition(world)
    world.project(this.camera)
    const rect = this.canvas.getBoundingClientRect()
    return {
      x: rect.left + (world.x * 0.5 + 0.5) * rect.width,
      y: rect.top + (-world.y * 0.5 + 0.5) * rect.height,
      width: rect.width,
      height: rect.height,
    }
  }

  memberIds(): string[] {
    return Array.from(this.meshes.keys())
  }

  meshPosition(cargoId: string): { x: number; y: number; z: number; scale: number } | null {
    const mesh = this.meshes.get(cargoId)
    if (!mesh) return null
    return { x: mesh.position.x, y: mesh.position.y, z: mesh.position.z, scale: mesh.scale.x }
  }

  dispose(): void {
    if (this.disposed) return
    this.disposed = true
    cancelAnimationFrame(this.raf)
    this.resizeObserver?.disconnect()
    this.resizeObserver = null
    for (const t of Array.from(this.transformTweens.values())) t.cancel()
    for (const t of Array.from(this.highlights.values())) t.cancel()
    this.transformTweens.clear()
    this.highlights.clear()
    this.canvas.removeEventListener('pointermove', this.onPointerMove)
    this.canvas.removeEventListener('pointerdown', this.onPointerDown)
    this.canvas.removeEventListener('pointerup', this.onPointerUp)
    this.canvas.removeEventListener('pointerleave', this.onPointerLeave)
    this.canvas.removeEventListener('wheel', this.onWheel)
    this.canvas.removeEventListener('contextmenu', this.preventContext)
    for (const mesh of this.meshes.values()) {
      mesh.geometry.dispose()
      mesh.material.dispose()
    }
    this.meshes.clear()
    for (const child of Array.from(this.containerGroup.children)) {
      if (child instanceof THREE.LineSegments) {
        child.geometry.dispose()
        ;(child.material as THREE.Material).dispose()
      }
    }
    for (const child of Array.from(this.floorGroup.children)) {
      if (child instanceof THREE.GridHelper) child.dispose()
    }
    this.renderer.dispose()
    if (this.canvas.parentNode) this.canvas.parentNode.removeChild(this.canvas)
    motionProbe.recordEngineDispose('composite-scene')
  }
}

export default function CompositeViewport3D({
  compositeId, members, envelope, selectedId, motionState, onSelect, onDragEnd, height = 380,
}: Props) {
  const hostRef = useRef<HTMLDivElement>(null)
  const engineRef = useRef<CompositeSceneEngine | null>(null)
  const [hoveredId, setHoveredId] = useState<string | null>(null)
  const [engineReady, setEngineReady] = useState(false)
  const onSelectRef = useRef(onSelect)
  const onDragEndRef = useRef(onDragEnd)
  onSelectRef.current = onSelect
  onDragEndRef.current = onDragEnd

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const engine = new CompositeSceneEngine(host, {
      onHover: (id) => setHoveredId(id),
      onSelect: (id) => onSelectRef.current(id),
      onDragEnd: (dx, dy) => onDragEndRef.current?.(dx, dy),
    })
    engineRef.current = engine
    setEngineReady(true)
    const win = window as unknown as {
      __compositeProbe?: Record<string, unknown>
    }
    win.__compositeProbe = {
      memberScreenPos: (id: string) => engine.memberScreenPosition(String(id)),
      meshPosition: (id: string) => engine.meshPosition(String(id)),
      memberIds: () => engine.memberIds(),
      canvasRect: () => {
        const rect = engine.canvas.getBoundingClientRect()
        return { x: rect.left, y: rect.top, width: rect.width, height: rect.height }
      },
    }
    return () => {
      delete win.__compositeProbe
      engine.dispose()
      engineRef.current = null
      setEngineReady(false)
    }
  }, [])

  useEffect(() => {
    const engine = engineRef.current
    if (!engine) return
    if (!members.length) return
    engine.setData(members, envelope, motionState)
  }, [members, envelope, motionState])

  useEffect(() => {
    engineRef.current?.setHighlight(selectedId)
  }, [selectedId])

  // eslint-disable-next-line react-hooks/exhaustive-deps
  const memberCount = members.length
  const stamp = compositeId || 'no-composite'

  return (
    <div
      className="composite-viewport"
      data-testid="composite-viewport"
      data-composite-id={stamp}
      data-motion-state={motionState}
      data-selected-id={selectedId || ''}
      data-hover-id={hoveredId || ''}
      data-engine-ready={engineReady ? '1' : '0'}
      data-member-count={memberCount}
      style={{ position: 'relative', height, width: '100%', borderRadius: 10, overflow: 'hidden', background: 'linear-gradient(180deg, #f7fafd 0%, #e9f0f8 100%)', border: '1px solid var(--ds-border, #E2E9F2)' }}
    >
      <div ref={hostRef} data-testid="composite-scene-host" style={{ position: 'absolute', inset: 0 }} />
      <div style={{ position: 'absolute', left: 10, top: 8, display: 'flex', gap: 8, alignItems: 'center', pointerEvents: 'none' }}>
        <span data-testid="composite-motion-badge" data-motion-state={motionState} style={{
          fontSize: 11, padding: '2px 8px', borderRadius: 999, background: 'rgba(255,255,255,0.85)',
          border: '1px solid #d8e3f0', color: '#2c4a70',
        }}>
          场景状态 · {motionState}
        </span>
        <span data-testid="composite-hover-badge" style={{ fontSize: 11, color: '#526174' }}>
          {hoveredId ? `悬停 ${hoveredId}` : selectedId ? `已选 ${selectedId}` : '悬停/点击/拖拽 3D 货物'}
        </span>
      </div>
      {motionState === 'loading' && (
        <div className="motion-scene-skeleton" data-testid="composite-scene-loading">场景加载中…</div>
      )}
      <div style={{
        position: 'absolute', right: 10, bottom: 8, fontSize: 11, color: '#5b7291',
        background: 'rgba(255,255,255,0.8)', padding: '2px 8px', borderRadius: 6, pointerEvents: 'none',
      }}>
        左键拖拽货物 · 右键拖动旋转视角 · 滚轮缩放
      </div>
    </div>
  )
}

/**
 * P3-V Motion Design System — pure runtime contract tests.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'

import {
  FEEDBACK_TABLE, MOTION_DURATION, MOTION_EASING, STATE_TRANSITIONS,
  MotionProbe, createTween, easingProgress, effectiveDuration, feedbackFor,
  lerp, motionCssVars, motionProbe,
} from '../src/design/motion.ts'

const here = dirname(fileURLToPath(import.meta.url))

test('duration and easing tokens are explicit and monotonic', () => {
  assert.deepEqual(MOTION_DURATION, {
    instant: 0, fast: 120, normal: 200, slow: 320, deliberate: 480, solve: 640,
  })
  const values = Object.values(MOTION_DURATION)
  for (let i = 1; i < values.length; i += 1) {
    assert.ok(values[i] >= values[i - 1], 'duration tokens must be non-decreasing')
  }
  assert.ok(String(MOTION_EASING.standard).startsWith('cubic-bezier('))
  assert.equal(MOTION_EASING.linear, 'linear')
})

test('every feedback state has a duration, easing and css class', () => {
  const states = ['idle', 'hover', 'selected', 'dragging', 'rotating', 'gravity',
    'loading', 'solving', 'validating', 'success', 'error'] as const
  for (const state of states) {
    const spec = FEEDBACK_TABLE[state]
    assert.ok(spec, `missing feedback spec for ${state}`)
    assert.ok(spec.duration > 0)
    assert.ok(spec.easing in MOTION_EASING)
    assert.ok(spec.cssClass.startsWith('motion-'))
    assert.ok(spec.description.length > 0)
    assert.equal(feedbackFor(state), spec)
  }
})

test('state transition table references valid states and easings', () => {
  const valid = new Set(Object.keys(FEEDBACK_TABLE))
  assert.ok(STATE_TRANSITIONS.length >= 12)
  for (const t of STATE_TRANSITIONS) {
    assert.ok(valid.has(t.from), `invalid from ${t.from}`)
    assert.ok(valid.has(t.to), `invalid to ${t.to}`)
    assert.ok(t.easing in MOTION_EASING, `invalid easing ${t.easing}`)
    assert.ok(t.duration >= 0)
    assert.ok(t.feedback.length > 0)
  }
  // key required journeys are documented
  const pairs = new Set(STATE_TRANSITIONS.map((t) => `${t.from}->${t.to}`))
  for (const pair of ['idle->hover', 'hover->selected', 'selected->dragging',
    'dragging->gravity', 'idle->solving', 'validating->success', 'validating->error']) {
    assert.ok(pairs.has(pair), `missing documented transition ${pair}`)
  }
})

test('easing curves are bounded, start at 0 and end at 1', () => {
  for (const name of Object.keys(MOTION_EASING)) {
    assert.equal(easingProgress(name, 0), 0)
    assert.ok(Math.abs(easingProgress(name, 1) - 1) < 1e-3, `${name} must end at 1`)
    let prev = -Infinity
    for (let i = 0; i <= 10; i += 1) {
      const v = easingProgress(name, i / 10)
      assert.ok(v >= -0.05 && v <= 1.2, `${name} out of range at ${i / 10}: ${v}`)
      if (name !== 'emphasized') assert.ok(v >= prev - 1e-6, `${name} should be monotonic`)
      prev = v
    }
  }
  assert.equal(lerp(0, 10, 0.25), 2.5)
})

test('reduced motion collapses durations to 0 and removes lift', () => {
  assert.equal(effectiveDuration(320, true), 0)
  assert.equal(effectiveDuration(320, false), 320)
  const reduced = motionCssVars(true)
  for (const key of ['fast', 'normal', 'slow', 'deliberate', 'solve']) {
    assert.equal(reduced[`--motion-duration-${key}`], '0ms')
  }
  assert.equal(reduced['--motion-lift-scale'], '1')
  assert.equal(reduced['--motion-stagger'], '0ms')
  const normal = motionCssVars(false)
  assert.equal(normal['--motion-duration-slow'], '320ms')
  assert.equal(normal['--motion-ease-standard'], MOTION_EASING.standard)
  assert.notEqual(normal['--motion-lift-scale'], '1')
})

test('motion.css provides reduced-motion fallbacks for OS and in-app switch', () => {
  const css = readFileSync(resolve(here, '../src/design/motion.css'), 'utf-8')
  assert.ok(css.includes('@media (prefers-reduced-motion: reduce)'))
  assert.ok(css.includes('html[data-v3-reduce-motion="1"]'))
  assert.ok(css.includes('animation-duration: 0.01ms !important'))
  assert.ok(css.includes('.motion-state-success'))
  assert.ok(css.includes('.motion-state-error'))
  assert.ok(css.includes('.page-transition'))
})

test('tween without rAF applies target synchronously and reports completion', () => {
  const calls: Array<number[]> = []
  let completed = false
  const handle = createTween({
    kind: 'unit-test', from: [0, 10], to: [5, 20], duration: 200,
    onUpdate: (values) => calls.push(values), onComplete: () => { completed = true },
  })
  assert.equal(calls.length, 1)
  assert.deepEqual(calls[0], [5, 20])
  assert.equal(completed, true)
  assert.equal(handle.active(), false)
  assert.equal(motionProbe.activeTweens, 0)
})

test('probe counts engine inits during active motion as rebuilds', () => {
  const probe = new MotionProbe()
  probe.recordEngineInit('scene')
  probe.recordEngineInit('scene')
  assert.equal(probe.engineInitCount, 2)
  assert.equal(probe.engineInitsByLabel.scene, 2)
  assert.equal(probe.rebuildsDuringMotion, 0)
  probe.tweenStarted('select-pulse')
  probe.recordEngineInit('scene')
  assert.equal(probe.rebuildsDuringMotion, 1)
  probe.tweenEnded('select-pulse')
  assert.equal(probe.activeTweens, 0)
  probe.recordEngineDispose('scene')
  assert.equal(probe.engineDisposeCount, 1)
  assert.equal(probe.engineAlive.scene, 2)
  probe.recordInteraction('select')
  probe.recordInteraction('select')
  probe.recordFeedback('selected')
  probe.recordCanonicalWrite('commit')
  const snap = probe.snapshot()
  assert.equal(snap.interactions && (snap.interactions as Record<string, number>).select, 2)
  assert.equal(snap.lastFeedback, 'selected')
  assert.equal(snap.canonicalWrites, 1)
  assert.equal(snap.reducedMotion, false)
  probe.reset()
  assert.equal(probe.engineInitCount, 0)
  assert.equal(probe.canonicalWrites, 0)
})

test('fps sampler resolves with a structured sample even without rAF', async () => {
  const probe = new MotionProbe()
  const sample = await probe.sampleFps(50, 48)
  assert.equal(sample.frames, 0)
  assert.equal(sample.fps, 0)
  assert.equal(sample.cargoCount, 48)
  assert.equal(sample.targetFps, 60)
  assert.equal(sample.meets60fpsTarget, false)
  assert.ok(sample.device.userAgent.length > 0)
  assert.ok(sample.recordedAt)
})

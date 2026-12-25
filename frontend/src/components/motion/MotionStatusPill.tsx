import { useEffect } from 'react'
import { FEEDBACK_TABLE, motionProbe, type MotionFeedbackState } from '../../design/motion'

/**
 * Motion-aware status pill for asynchronous states: loading / solving /
 * validating / success / error / idle.  Every transition is announced through
 * the motion probe and logged so browser tests can assert the states actually
 * occurred instead of merely checking CSS classes exist.
 */
export default function MotionStatusPill({
  state,
  label,
  detail,
  testId = 'motion-status',
}: {
  state: MotionFeedbackState
  label: string
  detail?: string
  testId?: string
}) {
  useEffect(() => {
    motionProbe.recordFeedback(state)
  }, [state])

  const spec = FEEDBACK_TABLE[state] || FEEDBACK_TABLE.idle
  const busy = state === 'solving' || state === 'validating' || state === 'loading'
  return (
    <span
      className={`motion-status-pill motion-state-${state}`}
      data-testid={testId}
      data-motion-state={state}
      data-motion-duration={spec.duration}
      data-motion-easing={spec.easing}
      data-motion-busy={busy ? '1' : '0'}
      title={spec.description}
    >
      <span className="motion-status-pill__dot" aria-hidden="true" />
      <span>{label}</span>
      {busy && <span className="motion-status-pill__bar" aria-hidden="true" />}
      {detail && <span style={{ opacity: 0.75 }}>{detail}</span>}
    </span>
  )
}

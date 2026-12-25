/**
 * Gate 5A: account login gate.
 *
 * Accounts are configured by hand in backend/accounts.json — there is NO
 * self-registration, NO email verification and NO password recovery. An
 * anonymous visitor sees only this screen; no business component is mounted
 * until the server returns a valid session.
 *
 * A freshly provisioned account must replace its initial password before any
 * business API is usable, so the only two states here are "login" and
 * "change initial password".
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, Button, Card, Form, Input, Typography } from 'antd'
import {
  changeAccessPassword,
  fetchModuleHint,
  loginAccess,
  primaryModuleLabel,
  saveSession,
  type AccessSession,
} from '../api/auth'

const { Title, Text, Paragraph } = Typography

type Stage = 'login' | 'password'

export default function Gate5Access({ children }: { children: React.ReactNode }) {
  const [stage, setStage] = useState<Stage>('login')
  const [pending, setPending] = useState<AccessSession | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // Every full page load starts at the login screen — no session is persisted.
  // `hasSession` only becomes true after a successful login in THIS mount, so
  // a pasted link / refreshed tab / reopened browser always asks for credentials.
  // The server re-validates the token on every business call as a second layer.
  const [hasSession, setHasSession] = useState(false)
  // Login subtitle: the first module this account can access, e.g. 智能报价.
  // Empty until the visitor types a username; never reveals account existence.
  const [systemLabel, setSystemLabel] = useState('')
  const hintTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const hintSeq = useRef(0)

  // "Sign in every visit": drop any token left in localStorage by a previous
  // session so it can never be reused to auto-unlock this or another tab.
  useEffect(() => { saveSession(null) }, [])

  const onUsernameChange = useCallback((value: string) => {
    if (hintTimer.current) clearTimeout(hintTimer.current)
    const username = (value || '').trim()
    if (!username) { setSystemLabel(''); return }
    const seq = ++hintSeq.current
    hintTimer.current = setTimeout(async () => {
      try {
        const hint = await fetchModuleHint(username)
        if (seq === hintSeq.current) setSystemLabel(primaryModuleLabel(hint.modules))
      } catch {
        if (seq === hintSeq.current) setSystemLabel('')
      }
    }, 400)
  }, [])

  const fail = (exc: unknown) => {
    const e = exc as { message?: string }
    setError(e?.message || '操作失败，请稍后重试')
    setBusy(false)
  }

  const onLogin = useCallback(async (values: { username?: string; password?: string }) => {
    const username = (values.username || '').trim()
    const password = values.password || ''
    // Keep the form visually calm: no per-field red rules on open. A missing
    // credential is reported once in the top alert instead of two red lines.
    if (!username || !password) {
      setError('请输入公司邮箱和密码')
      return
    }
    setBusy(true); setError(null); setNotice(null)
    try {
      const session = await loginAccess(username, password)
      if (session.must_change_password) {
        // Store the token so /change-password can authenticate, but do NOT mark
        // the app as unlocked — no business component is rendered yet.
        saveSession(session)
        setPending(session)
        setStage('password')
        setNotice('这是初始密码。为保护账号安全，请先设置您自己的密码。')
      } else {
        saveSession(session)
        setHasSession(true)
      }
    } catch (exc) {
      fail(exc)
      // A failed login must not leave a half-valid session behind.
      saveSession(null)
    } finally { setBusy(false) }
  }, [])

  const onChangePassword = useCallback(async (values: {
    old_password: string; new_password: string; confirm_password: string
  }) => {
    setBusy(true); setError(null)
    try {
      await changeAccessPassword({
        old_password: values.old_password,
        new_password: values.new_password,
        confirm_password: values.confirm_password,
      })
      // Password change revokes the temporary token; log in again with the new
      // password to obtain a fully authorised session.
      const session = await loginAccess(pending?.username || '', values.new_password)
      saveSession(session)
      setPending(null)
      setHasSession(true)
      setNotice('密码已更新，欢迎使用。')
    } catch (exc) { fail(exc) }
    finally { setBusy(false) }
  }, [pending])

  if (hasSession) return <>{children}</>

  const identity = pending?.display_name || pending?.username || ''

  return <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16, background: '#F3F6FA' }}>
    <Card style={{ width: 'min(360px, calc(100vw - 32px))', boxShadow: '0 8px 28px rgba(18,61,112,.12)' }}>
      {error && <Alert type="error" showIcon message={error} closable onClose={() => setError(null)} style={{ marginBottom: 12 }} />}
      {notice && <Alert type="success" showIcon message={notice} closable onClose={() => setNotice(null)} style={{ marginBottom: 12 }} />}

      {stage === 'login' ? (
        <>
          <Title level={3} style={{ marginBottom: 4 }}>登录</Title>
          <Paragraph type="secondary" style={{ minHeight: 20, marginBottom: 20 }}>
            {systemLabel ? `登录${systemLabel}` : ' '}
          </Paragraph>
          <Form layout="vertical" onFinish={onLogin} onValuesChange={(changed) => {
            if ('username' in changed) onUsernameChange(String(changed.username ?? ''))
          }}>
            <Paragraph type="secondary" style={{ marginTop: -12, marginBottom: 12, fontSize: 12 }}>
              首次使用请使用公司邮箱登录，初始密码由管理员提供，登录后请自行改密。
            </Paragraph>
            <Form.Item label="公司邮箱" name="username" required style={{ marginBottom: 12 }}>
              <Input placeholder="请输入公司邮箱" autoComplete="new-password" readOnly onFocus={(e) => e.currentTarget.removeAttribute('readonly')} />
            </Form.Item>
            <Form.Item label="密码" name="password" required style={{ marginBottom: 16 }}>
              <Input.Password placeholder="请输入密码" autoComplete="new-password" />
            </Form.Item>
            <Button type="primary" htmlType="submit" block loading={busy}>登录</Button>
          </Form>
        </>
      ) : (
        <Form layout="vertical" onFinish={onChangePassword} requiredMark={false}>
          <Paragraph type="secondary">当前账号：<Text strong>{identity}</Text></Paragraph>
          <Form.Item label="初始密码" name="old_password" rules={[{ required: true, message: '请输入初始密码' }]}>
            <Input.Password autoComplete="current-password" />
          </Form.Item>
          <Form.Item label="新密码（至少 8 位）" name="new_password" rules={[{ required: true, min: 8, message: '新密码至少 8 位' }]}>
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <Form.Item label="确认新密码" name="confirm_password" dependencies={['new_password']} rules={[
            { required: true, message: '请再次输入新密码' },
            ({ getFieldValue }) => ({
              validator: (_, value) => value === getFieldValue('new_password')
                ? Promise.resolve() : Promise.reject(new Error('两次输入的新密码不一致')),
            }),
          ]}><Input.Password autoComplete="new-password" /></Form.Item>
          <Button type="primary" htmlType="submit" block loading={busy}>设置新密码并进入</Button>
        </Form>
      )}
    </Card>
  </div>
}

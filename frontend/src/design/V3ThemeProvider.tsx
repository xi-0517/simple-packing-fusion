import { useEffect, useState } from 'react'
import { ConfigProvider, theme as antdTheme } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import type { ReactNode } from 'react'
import { loadPreferences } from './preferences'
import type { ViewPreferences } from './preferences'

/**
 * 让 antd 组件库与 Design System 2.0 使用同一偏好来源。
 * 深色沉浸模式下启用 antd darkAlgorithm，避免"深色外壳 + 纯白卡片"的极端对比。
 */
export default function V3ThemeProvider({ children }: { children: ReactNode }) {
  const [prefs, setPrefs] = useState<ViewPreferences>(() => loadPreferences())

  useEffect(() => {
    const root = document.documentElement
    const handler = (e: Event) => setPrefs({ ...(e as CustomEvent<ViewPreferences>).detail })
    root.addEventListener('v3:prefschange', handler)
    return () => root.removeEventListener('v3:prefschange', handler)
  }, [])

  const isDark = prefs.theme === 'dark'
  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: isDark ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
        token: {
          colorPrimary: isDark ? '#5B9BEF' : '#246BCE',
          borderRadius: 10,
          fontFamily: 'Inter, "Microsoft YaHei", "PingFang SC", sans-serif',
        },
      }}
    >
      {children}
    </ConfigProvider>
  )
}

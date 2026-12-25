/**
 * Simple Packing Fusion — unified entry.
 *
 * Shell: Design System 2.0 theme + Gate 5A login gate + Fusion workbench shell.
 * Styling order matters: tokens → legacy shell base → v3 overrides.
 */
import React from 'react'
import ReactDOM from 'react-dom/client'
import { App as AntApp } from 'antd'
import App from './App'
import Gate5Access from './pages/Gate5Access'
import V3ThemeProvider from './design/V3ThemeProvider'
import { installMotionEnvironment } from './design/motion'
import './design/tokens.css'
import './styles.css'
import './design/v3-shell.css'
import './design/motion.css'
import './design/p31.css'

// P3-V: sync CSS motion tokens + reduced-motion preference (OS media query and
// in-app switch) and expose the read-only motion probe before first render.
installMotionEnvironment()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <V3ThemeProvider>
      <AntApp>
        <Gate5Access>
          <App />
        </Gate5Access>
      </AntApp>
    </V3ThemeProvider>
  </React.StrictMode>,
)

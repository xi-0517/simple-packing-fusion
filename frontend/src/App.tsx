/**
 * Simple Packing Fusion — shell.
 *
 * Only packing-related modules are mounted here:
 *   - simple-packing  (简易智能装箱 / 专业工作台 / 三维交互)
 *   - excel           (Excel 货物导入)
 *   - customer-rules  (客户规则中心)
 *   - hybrid-lab      (Hybrid 求解实验 — development/test only on the API side)
 *
 * Access is governed by the signed session (`modules` / `role`). Menu entries a
 * session cannot use are hidden; a page the session loses access to falls back
 * to the first allowed page instead of rendering an unauthorised view.
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Button, Layout, Menu, Space, Tag, Typography } from 'antd'
import type { MenuProps } from 'antd'
import {
  AppstoreOutlined,
  AuditOutlined,
  ExperimentOutlined,
  FileExcelOutlined,
  LogoutOutlined,
  TableOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons'
import SimplePacking from './pages/SimplePacking'
import ExcelCargoImport from './pages/ExcelCargoImport'
import CustomerRulesPage from './pages/CustomerRulesPage'
import HybridLabPage from './pages/HybridLabPage'
import CompositeWorkbenchPage from './pages/CompositeWorkbenchPage'
import RuleCenterV2Page from './pages/RuleCenterV2Page'
import { loadSession, logoutAccess, saveSession } from './api/auth'
import type { AuthSession } from './api/auth'

const { Header, Content, Sider } = Layout
const { Text } = Typography

const APP_VERSION = '1.0.0'
const DEFAULT_PAGE = 'simple-packing' as const

type PageKey = 'simple-packing' | 'composite' | 'excel' | 'customer-rules' | 'rule-v2' | 'hybrid-lab'

type NavItem = {
  key: PageKey
  icon: React.ReactNode
  label: string
  /** Module key the account must hold (admin role always passes). */
  module: string
}

const NAV_ITEMS: NavItem[] = [
  { key: 'simple-packing', icon: <ThunderboltOutlined />, label: '简易智能装箱', module: 'simple-packing' },
  { key: 'composite', icon: <AppstoreOutlined />, label: '组合装柜工作台', module: 'simple-packing' },
  { key: 'excel', icon: <FileExcelOutlined />, label: 'Excel 货物导入', module: 'excel' },
  { key: 'customer-rules', icon: <TableOutlined />, label: '客户规则中心', module: 'customer-rules' },
  { key: 'rule-v2', icon: <AuditOutlined />, label: '规则中心 V2', module: 'simple-packing' },
  { key: 'hybrid-lab', icon: <ExperimentOutlined />, label: 'Hybrid 求解实验', module: 'loading-experiments' },
]

function canUse(session: AuthSession | null, moduleKey: string): boolean {
  if (!session) return false
  if (session.role === 'admin') return true
  // Legacy sessions issued before module scoping carry no list: allow the
  // default packing workspace only, never the experimental pages.
  if (!session.modules) return moduleKey === 'simple-packing'
  return session.modules.includes(moduleKey)
}

export default function App() {
  const session = loadSession()
  const allowedItems = useMemo(
    () => NAV_ITEMS.filter((item) => canUse(session, item.module)),
    [session],
  )
  const [page, setPage] = useState<PageKey>(DEFAULT_PAGE)

  const menuItems: MenuProps['items'] = allowedItems.map((item) => ({
    key: item.key,
    icon: item.icon,
    label: item.label,
  }))

  const navigate = useCallback((target: string) => {
    const match = NAV_ITEMS.find((item) => item.key === target)
    if (match && canUse(loadSession(), match.module)) {
      setPage(match.key)
    }
  }, [])

  // A session that can no longer use the current page falls back to the first
  // page it may open.
  useEffect(() => {
    if (allowedItems.length === 0) return
    if (!allowedItems.some((item) => item.key === page)) {
      setPage(allowedItems[0].key)
    }
  }, [allowedItems, page])

  const onLogout = useCallback(() => {
    void logoutAccess().catch(() => undefined).finally(() => {
      saveSession(null)
      window.location.reload()
    })
  }, [])

  const displayName = session?.display_name || session?.username || '未登录'
  const roleLabel = session?.role === 'admin' ? '管理员' : '员工'

  return (
    <Layout className="app-layout">
      <Sider
        width={236}
        breakpoint="lg"
        collapsedWidth="72"
        collapsible
        className="app-sider app-sider--desktop"
        data-testid="app-sider"
      >
        <div className="brand">
          <div className="brand-mark">SPF</div>
          <div className="brand-copy">
            <strong>简易智能装箱</strong>
            <span>Simple Packing Fusion</span>
          </div>
        </div>
        <Menu
          theme="dark"
          mode="inline"
          selectedKeys={[page]}
          items={menuItems}
          onClick={({ key }) => navigate(String(key))}
        />
        <div className="sider-footer">
          <div className="sider-status-dot" />
          <span>本地模式 · 模块化单体</span>
        </div>
      </Sider>
      <Layout>
        <Header className="app-header">
          <div className="app-header__title">
            <Text type="secondary">SIMPLE PACKING FUSION</Text>
            <Text strong>简易智能装箱工作台</Text>
          </div>
          <Space size={12}>
            <Tag color="blue">v{APP_VERSION}</Tag>
            <Text type="secondary">{displayName}（{roleLabel}）</Text>
            <Button size="small" icon={<LogoutOutlined />} onClick={onLogout}>
              退出登录
            </Button>
          </Space>
        </Header>
        <Content className="app-content">
          <div key={page} className="page-transition" data-testid={`page-${page}`}>
            {page === 'simple-packing' && <SimplePacking onNavigate={navigate} />}
            {page === 'composite' && <CompositeWorkbenchPage onNavigate={navigate} />}
            {page === 'excel' && <ExcelCargoImport onSendToLoading={() => navigate('simple-packing')} />}
            {page === 'customer-rules' && <CustomerRulesPage onNavigate={navigate} />}
            {page === 'rule-v2' && <RuleCenterV2Page />}
            {page === 'hybrid-lab' && <HybridLabPage onNavigate={navigate} />}
          </div>
          <div className="footer-note">
            简易智能装箱 · 导出方案上线前仍需人工复核 · 不把启发式分数当作真实装载保证
          </div>
        </Content>
      </Layout>
    </Layout>
  )
}

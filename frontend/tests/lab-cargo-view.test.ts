/**
 * 货物明细池：件数、分组、状态筛选的纯函数测试。
 *
 * 这里最关键的一条是"包装件数 ≠ 商品数量"：池子里的行数必须等于箱单展开后的
 * 物理包装数，不能是 PCS，也不能是一个货名一行。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  buildPool, filterPool, packageRow, poolTotals, statusLabel,
} from '../src/components/loading3d/lab/labCargoView.ts'

const pkg = (over: Record<string, unknown> = {}) => ({
  package_id: 'A-1',
  cargo_name: '木箱 A',
  length_mm: 1200,
  width_mm: 1000,
  height_mm: 800,
  weight_kg: 300,
  weight_known: true,
  weight_semantics_label: '毛重',
  has_geometry: true,
  can_rotate_90: true,
  issues: [],
  ...over,
})

test('一条包装记录 → 一行；缺尺寸标"尺寸待确认"且禁止物理操作', () => {
  const row = packageRow(pkg({ height_mm: null }), 'AVAILABLE')
  assert.equal(row!.has_geometry, false)
  assert.equal(row!.spec, '尺寸待确认')
  assert.equal(row!.length_mm, 1200)
})

test('缺重量/只有净重：显示口径但标为未确认', () => {
  const row = packageRow(pkg({ weight_known: false, weight_semantics_label: '净重' }))
  assert.equal(row!.weight_known, false)
  assert.equal(row!.weight_label, '净重')
})

test('分组按货名，同名多规格标"多规格"；件数按包装行数', () => {
  const packages = [
    pkg({ package_id: 'A-1' }),
    pkg({ package_id: 'A-2' }),
    pkg({ package_id: 'A-3', length_mm: 1600 }),
    pkg({ package_id: 'B-1', cargo_name: '木箱 B', length_mm: 900, width_mm: 900, height_mm: 1200 }),
  ]
  const groups = buildPool(packages, {})
  assert.equal(groups.length, 2)
  const a = groups.find((g) => g.key === '木箱 A')!
  assert.equal(a.total, 3)
  assert.equal(a.spec, '多规格')
  const b = groups.find((g) => g.key === '木箱 B')!
  assert.equal(b.total, 1)
  assert.equal(b.spec, '900×900×1200')
})

test('状态来自会话：已放置计入 placed，操作中不算可取用', () => {
  const packages = [pkg({ package_id: 'A-1' }), pkg({ package_id: 'A-2' })]
  const groups = buildPool(packages, { 'A-1': 'LAB_PLACED', 'A-2': 'RESERVED' })
  const totals = poolTotals(groups)
  assert.equal(totals.total, 2)
  assert.equal(totals.placed, 1)
  assert.equal(totals.busy, 1)
  assert.equal(totals.available, 0)
  assert.equal(statusLabel('RESERVED'), '操作中')
  assert.equal(statusLabel('RETURNED'), '待装')
})

test('缺尺寸的包装不计入"待装可取用"，但仍在总数里', () => {
  const packages = [pkg({ package_id: 'A-1' }), pkg({ package_id: 'X-1', length_mm: null })]
  const totals = poolTotals(buildPool(packages, {}))
  assert.equal(totals.total, 2)
  assert.equal(totals.available, 1)
})

test('搜索匹配货名/规格/package_id；状态筛选互斥', () => {
  const packages = [
    pkg({ package_id: 'A-1' }),
    pkg({ package_id: 'B-1', cargo_name: '纸箱 B', length_mm: 600, width_mm: 400, height_mm: 350 }),
  ]
  const groups = buildPool(packages, { 'B-1': 'LAB_PLACED' })
  assert.equal(filterPool(groups, '纸箱', 'all').length, 1)
  assert.equal(filterPool(groups, '600×400×350', 'all').length, 1)
  assert.equal(filterPool(groups, 'A-1', 'all').length, 1)
  assert.equal(filterPool(groups, '', 'placed').length, 1)
  assert.equal(filterPool(groups, '', 'available')[0].rows[0].id, 'A-1')
  assert.equal(filterPool(groups, '不存在', 'all').length, 0)
})

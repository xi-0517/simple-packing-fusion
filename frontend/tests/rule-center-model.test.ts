/**
 * V4.4 规则中心纯函数模型测试（不依赖 DOM）。
 *
 * 重点：REVIEW / UNSUPPORTED / DISABLED / PARTIAL 以及 effective=false 的 ACTIVE
 * 都不得显示为“已生效”；条件树编辑不修改入参；测试货物 JSON 解析安全返回错误。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  addChild, describeCondition, emptyGroup, isGroup, newLeaf, parseTestPackages,
  removeAtPath, SEVERITY_LABEL, statusPresentation, updateAtPath,
  type ConditionNode, type Group,
} from '../src/pages/ruleCenterModel.ts'

test('isGroup / emptyGroup / newLeaf 基础形状', () => {
  assert.equal(isGroup(emptyGroup('OR')), true)
  assert.equal(isGroup(newLeaf()), false)
  assert.deepEqual(emptyGroup('OR'), { logic: 'OR', children: [] })
  assert.deepEqual(newLeaf(), { field: 'package_type', op: 'equals', value: '' })
})

test('addChild 返回新树，不修改原条件组', () => {
  const root = emptyGroup('AND')
  const next = addChild(root, newLeaf('cargo_id', 'starts_with', 'AB'))
  assert.equal(root.children.length, 0)
  assert.equal(next.children.length, 1)
  assert.notEqual(next, root)
})

test('updateAtPath 支持嵌套组与新叶子', () => {
  const leaf = newLeaf('length_mm', 'greater_than', '2000')
  const nested: Group = addChild(emptyGroup('AND'), emptyGroup('OR'))
  const withLeaf = updateAtPath(nested, [0], (node) =>
    addChild(node as Group, leaf)) as Group
  const inner = withLeaf.children[0] as Group
  assert.equal(inner.children.length, 1)
  assert.equal((inner.children[0] as Record<string, unknown>).field, 'length_mm')

  // 更新具体叶子
  const edited = updateAtPath(withLeaf, [0, 0], () => ({
    field: 'length_mm', op: 'greater_equal', value: '2200',
  })) as Group
  assert.deepEqual(((edited.children[0] as Group).children[0] as Record<string, unknown>).op, 'greater_equal')

  // 越界路径不改动
  const untouched = updateAtPath(withLeaf, [9], (n) => n)
  assert.deepEqual(untouched, withLeaf)
})

test('removeAtPath 删除子节点与根节点', () => {
  const tree: Group = {
    logic: 'AND',
    children: [
      newLeaf('cargo_id', 'equals', 'A1'),
      { logic: 'OR', children: [newLeaf('cargo_id', 'equals', 'B1'), newLeaf('cargo_id', 'equals', 'B2')] },
    ] as ConditionNode[],
  }
  const removed = removeAtPath(tree, [1, 0]) as Group
  assert.equal((removed.children[1] as Group).children.length, 1)
  assert.equal((tree.children[1] as Group).children.length, 2)
  assert.equal(removeAtPath(tree, []), null)
})

test('describeCondition 输出 AND/OR 嵌套摘要', () => {
  const tree: Group = {
    logic: 'AND',
    children: [
      newLeaf('cargo_id', 'starts_with', 'AB'),
      { logic: 'OR', children: [newLeaf('length_mm', 'greater_than', 2000)] },
    ] as ConditionNode[],
  }
  const text = describeCondition(tree, { cargo_id: 'CASE No.', length_mm: '长度' },
    { starts_with: '前缀为', greater_than: '大于' })
  assert.match(text, /CASE No\. 前缀为 AB/)
  assert.match(text, / 且 /)
  assert.match(text, /\(长度 大于 2000\)/)
  assert.equal(describeCondition(null), '无条件')
  assert.equal(describeCondition(emptyGroup()), '（空条件组）')
})

test('只有 ACTIVE 且 effective=true 才显示已生效', () => {
  const active = statusPresentation('ACTIVE', true)
  assert.equal(active.effective, true)
  assert.match(active.label, /已生效/)
  for (const [status, effective] of [
    ['ACTIVE', false], ['PARTIAL', true], ['REVIEW', true], ['UNSUPPORTED', true],
    ['DISABLED', true], ['SOMETHING_NEW', true],
  ] as Array<[string, boolean]>) {
    const shown = statusPresentation(status, effective)
    assert.equal(shown.effective, false, `${status} 不得显示为生效`)
    assert.doesNotMatch(shown.label, /^已生效/)
  }
  assert.match(statusPresentation('REVIEW', false).label, /REVIEW/)
  assert.match(statusPresentation('UNSUPPORTED', false).label, /UNSUPPORTED/)
})

test('SEVERITY_LABEL 覆盖 HARD/SOFT/PREFERENCE', () => {
  assert.ok(SEVERITY_LABEL.HARD)
  assert.ok(SEVERITY_LABEL.SOFT)
  assert.ok(SEVERITY_LABEL.PREFERENCE)
})

test('parseTestPackages 成功与失败路径', () => {
  const ok = parseTestPackages('[{"cargo_id":"A1","length_mm":1000}]')
  assert.equal(ok.ok, true)
  if (ok.ok) {
    assert.equal(ok.rows.length, 1)
    assert.equal(ok.rows[0].cargo_id, 'A1')
  }
  const notArray = parseTestPackages('{"cargo_id":"A1"}')
  assert.equal(notArray.ok, false)
  if (!notArray.ok) assert.match(notArray.error, /数组/)
  const bad = parseTestPackages('[{')
  assert.equal(bad.ok, false)
  if (!bad.ok) assert.ok(bad.error.length > 0)
})

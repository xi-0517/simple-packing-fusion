/**
 * 人工装柜复验结论的展示口径（回归用例）。
 *
 * 要钉死的是这一条：**"还有货没装"不能被读成"装不下"**。
 * 服务端 validator 把 UNPLACED / MISSING_PLACEMENT 记成 error，因此单柜
 * validation_status 曾经是 INFEASIBLE；方案级又因为剔除这两个码而是
 * CONDITIONAL。屏幕上于是同时出现"条件性"和"不可行"——用户看到的就是
 * "40GP 装不下 2 个箱子"。这里锁住展示层不得再把二者混为一谈。
 */

import assert from 'node:assert/strict'
import test from 'node:test'

import {
  binRows, binStatusLabel, deliveryBlockReason, fillCounts, isFillIncomplete, stateTag,
  verdictHeadline, verdictMeta, verdictStatusOf,
} from '../src/components/manual/manualVerdict.ts'

/** 服务端真实返回过的形状（人工草案 2/30，证据只有净重）。 */
const PARTIAL_VERDICT = {
  status: 'PARTIAL',
  hard_error_codes: [],
  customer_error_codes: [],
  evidence_codes: ['NET_ONLY_WEIGHT'],
  warning_codes: ['NET_ONLY_WEIGHT'],
  entry_blocked: [],
  fill_complete: false,
  fill_codes: ['MISSING_PLACEMENT', 'UNPLACED'],
  placed_count: 2,
  unplaced_count: 28,
  per_container: [{
    label: 'slot-0',
    validation_status: 'PARTIAL',
    error_codes: ['MISSING_PLACEMENT', 'UNPLACED'],
    warning_codes: ['NET_ONLY_WEIGHT'],
    fill_complete: false,
    fill_codes: ['MISSING_PLACEMENT', 'UNPLACED'],
    placed_count: 2,
    unplaced_count: 28,
    entry_state: 'ANALYSED',
    entry_blocked: [],
  }],
}

test('PARTIAL 不是"装不下"：结论里必须出现"未装完"，不得出现"不可行"', () => {
  const text = verdictHeadline(PARTIAL_VERDICT)
  assert.match(text, /未装完/)
  assert.match(text, /不是"装不下"/)
  assert.ok(!text.includes('不可行'), text)
})

test('PARTIAL 的标签与色调不是红色', () => {
  assert.equal(verdictMeta('PARTIAL').label, '未装完')
  assert.notEqual(verdictMeta('PARTIAL').color, 'red')
})

test('状态标签不再把 VALIDATED_PLAN 说成"已通过"', () => {
  const tag = stateTag('VALIDATED_PLAN', PARTIAL_VERDICT)
  assert.ok(!tag.text.includes('已通过'), tag.text)
  assert.match(tag.text, /已复验/)
  assert.match(tag.text, /未装完/)
  assert.notEqual(tag.color, 'green')
})

test('VALIDATED_PLAN + CONDITIONAL 也不得显示为通过', () => {
  const tag = stateTag('VALIDATED_PLAN', { ...PARTIAL_VERDICT, status: 'CONDITIONAL', fill_complete: true })
  assert.equal(tag.text, '已复验 · 条件性')
  assert.equal(tag.color, 'gold')
})

test('VALIDATED_PLAN + INFEASIBLE 是红色且写"不可行"', () => {
  const tag = stateTag('VALIDATED_PLAN', { status: 'INFEASIBLE', hard_error_codes: ['OVERLAP'] })
  assert.equal(tag.color, 'red')
  assert.match(tag.text, /不可行/)
})

test('DRAFT_PLAN 没有结论时不会被当成已复验', () => {
  assert.equal(stateTag('DRAFT_PLAN', null).text, '人工草案（未验证）')
  assert.equal(verdictStatusOf(null), '')
  assert.match(verdictHeadline(null), /尚无服务端复验结论/)
})

test('CONDITIONAL 但没装完时，不能说"已装完"，件数要放在前面', () => {
  const text = verdictHeadline({
    status: 'CONDITIONAL',
    evidence_codes: ['NET_ONLY_WEIGHT'],
    fill_complete: false,
    placed_count: 2,
    unplaced_count: 28,
  })
  assert.ok(!text.includes('已装完'), text)
  assert.match(text, /28 件未装/)
  assert.match(text, /NET_ONLY_WEIGHT/)
})

test('CONDITIONAL 且真的装完时才说清单已全部落位', () => {
  const text = verdictHeadline({
    status: 'CONDITIONAL', evidence_codes: ['NET_ONLY_WEIGHT'],
    fill_complete: true, placed_count: 30, unplaced_count: 0,
  })
  assert.match(text, /清单已全部落位/)
})

test('未装数来自服务端字段，不从货物池长度臆测', () => {
  assert.deepEqual(fillCounts(PARTIAL_VERDICT), { placed: 2, unplaced: 28 })
  // 只有逐柜明细时也能汇总（旧快照可能没有方案级计数）。
  const onlyBins = { per_container: PARTIAL_VERDICT.per_container }
  assert.deepEqual(fillCounts(onlyBins), { placed: 2, unplaced: 28 })
})

test('fill_complete 缺失时按未完成处理，绝不当成装完', () => {
  assert.equal(isFillIncomplete({ per_container: [{ placed_count: 2, unplaced_count: 28 }] }), true)
  assert.equal(isFillIncomplete({ fill_complete: true, unplaced_count: 0 }), false)
  assert.equal(isFillIncomplete({ fill_complete: false }), true)
  // 空对象 / null：没有依据就不下"装完了"的结论。
  assert.equal(isFillIncomplete({}), false)
  assert.equal(isFillIncomplete(null), false)
})

test('不可出运要给具体原因，不能说"系统默认"', () => {
  assert.match(deliveryBlockReason(PARTIAL_VERDICT), /还没装完/)
  assert.match(deliveryBlockReason({ status: 'INFEASIBLE', hard_error_codes: ['OVERLAP'] }), /OVERLAP/)
  assert.match(deliveryBlockReason({ status: 'CONDITIONAL', customer_error_codes: ['CUSTOMER_MIN_LAYERS_VIOLATED'],
    evidence_codes: ['NET_ONLY_WEIGHT'] }), /客户规则/)
  assert.match(deliveryBlockReason(null), /还没有运行服务端复验/)
})

test('逐柜明细保留原状态与 error 码，不做二次美化', () => {
  const rows = binRows(PARTIAL_VERDICT)
  assert.equal(rows.length, 1)
  assert.equal(rows[0].label, 'slot-0')
  assert.equal(rows[0].status, 'PARTIAL')
  assert.deepEqual(rows[0].errors, ['MISSING_PLACEMENT', 'UNPLACED'])
  assert.equal(binStatusLabel('PARTIAL').label, '未装完')
  assert.equal(binStatusLabel('INFEASIBLE').color, 'red')
})

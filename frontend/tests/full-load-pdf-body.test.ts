/**
 * 满载寻优 PDF 请求体的组装口径。
 *
 * 这条测试钉的是一个容易被"统一一下"消灭掉的差异：后端把
 * `images` 缺失 / 空对象 / 非空 当成三件不同的事（不加页 / 缺图说明页 / 实景页）。
 * 前端在这里必须如实表达"我到底有没有要放图"，而不是一律填 `{}`。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { buildEngineeringPdfBody, buildFullLoadPdfBody } from '../src/api/fullLoadPdfBody.ts'

const RESULT = { result_id: 'r-1', result: { per_bin: [] } }
const FROZEN = { plan_id: 'p-1', plan_hash: 'h'.repeat(64) }

test('老调用：不带截图，请求体里不能出现 images 字段', () => {
  const body = buildFullLoadPdfBody(RESULT, '箱单.xlsx')
  assert.equal('images' in body, false)
  assert.equal('slot' in body, false)
  assert.equal(body.file_name, '箱单.xlsx')
})

test('要放图但没截到：images 必须是空对象，不能省略', () => {
  const body = buildFullLoadPdfBody(RESULT, null, { images: {}, slot: 0 })
  assert.deepEqual(body.images, {})
  assert.equal(body.slot, 0)
})

test('正常截图：四视角原样带上，不改键名', () => {
  const images = {
    iso: 'data:image/jpeg;base64,AAA',
    top: 'data:image/jpeg;base64,BBB',
    front: 'data:image/jpeg;base64,CCC',
    side: 'data:image/jpeg;base64,DDD',
  }
  const body = buildFullLoadPdfBody(RESULT, 'x.xlsx', { images, slot: 2 })
  assert.deepEqual(body.images, images)
  assert.equal(body.slot, 2)
  assert.equal(body.file_name, 'x.xlsx')
})

test('未给文件名时显式 null，不要 undefined', () => {
  const body = buildFullLoadPdfBody(RESULT)
  assert.equal(body.file_name, null)
})

test('captures 传 null 与不传等价（都按老格式走）', () => {
  assert.equal('images' in buildFullLoadPdfBody(RESULT, null, null), false)
  assert.equal('images' in buildFullLoadPdfBody(RESULT, null, undefined), false)
})

test('slot 0 不能被当成"没给"丢掉', () => {
  const body = buildFullLoadPdfBody(RESULT, null, { images: {}, slot: 0 })
  assert.equal(body.slot, 0)
})

/* 工程报告（客户展示版 / 内部工程版）按柜位分组，形状不同但三态口径相同。 */

test('工程报告：不传 scenes 时请求体里不能出现该字段', () => {
  const body = buildEngineeringPdfBody(FROZEN, '箱单.xlsx')
  assert.equal('scenes' in body, false)
  assert.equal(body.file_name, '箱单.xlsx')
})

test('工程报告：scenes 传空对象要保留（这是"明确没截到图"）', () => {
  const body = buildEngineeringPdfBody(FROZEN, null, {})
  assert.deepEqual(body.scenes, {})
})

test('工程报告：null 与不传等价', () => {
  assert.equal('scenes' in buildEngineeringPdfBody(FROZEN, null, null), false)
  assert.equal('scenes' in buildEngineeringPdfBody(FROZEN, null, undefined), false)
})

test('工程报告：多柜按键分组原样带上，键是字符串柜位号', () => {
  const scenes = {
    0: { iso: 'data:image/jpeg;base64,AAA', top: 'data:image/jpeg;base64,BBB' },
    2: { iso: 'data:image/jpeg;base64,CCC' },
  }
  const body = buildEngineeringPdfBody(FROZEN, null, scenes)
  assert.deepEqual(body.scenes, scenes)
  assert.deepEqual(Object.keys(body.scenes ?? {}), ['0', '2'])
})

test('工程报告：空柜位的内层对象不被吞掉', () => {
  // 一个柜位只截到一张也算有图；一张都没有时内层是 {}，外层仍是"有这一柜"，
  // 别在这里 filter 掉——后端要靠外层键判断"这一柜试过了但没成"。
  const body = buildEngineeringPdfBody(FROZEN, null, { 1: {} })
  assert.deepEqual(body.scenes, { 1: {} })
})

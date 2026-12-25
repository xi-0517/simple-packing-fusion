/**
 * 报告命名：用户填的名字怎么变成文件名。
 *
 * 这张测试钉的是"屏幕显示的名字 = 存下来的名字 = 报告里印的名字"这条一致性。
 * 三个面板共用同一个函数，任何一处自己拼 `.pdf`，就会出现 `xx.pdf.pdf`，或者
 * 屏幕上写着"示例机械三柜"实际存成"满载寻优_r-1_20261208.pdf"。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { reportFileName, sanitizeReportName, REPORT_NAME_MAX } from '../src/api/reportNaming.ts'
import { buildFullLoadPdfBody, buildEngineeringPdfBody } from '../src/api/fullLoadPdfBody.ts'

test('正常中文名原样保留', () => {
  assert.equal(sanitizeReportName('示例机械-3柜-8月批次'), '示例机械-3柜-8月批次')
  assert.equal(sanitizeReportName('  DEMO2026001 装柜  '), 'DEMO2026001 装柜')
})

test('用户自己带的 .pdf 要剥掉，不能出现 xx.pdf.pdf', () => {
  assert.equal(reportFileName('示例机械装柜.pdf', '满载寻优报告'), '示例机械装柜.pdf')
  assert.equal(reportFileName('示例机械装柜.PDF', '满载寻优报告'), '示例机械装柜.pdf')
  assert.equal(reportFileName('示例机械装柜.pdf.pdf', '满载寻优报告'), '示例机械装柜.pdf')
})

test('路径分隔符与 Windows 保留字符换成下划线', () => {
  assert.equal(sanitizeReportName('客户/示例机械:3柜*报告?"<>|'), '客户_示例机械_3柜_报告_____')
  // 路径穿越必须被中和：分隔符换成下划线，且首尾的点会被去掉。
  assert.equal(sanitizeReportName('..\\..\\etc\\passwd'), '_.._etc_passwd')
})

test('控制字符换成空格，连续空白压成一个', () => {
  assert.equal(sanitizeReportName('示例机械\t\n3柜   报告'), '示例机械 3柜 报告')
  assert.equal(sanitizeReportName('示例机械\u0000装柜'), '示例机械 装柜')
})

test('只剩标点/下划线视为没填，回落到默认名', () => {
  assert.equal(sanitizeReportName('___'), '')
  assert.equal(sanitizeReportName('  ...  '), '')
  assert.equal(reportFileName('___', '满载寻优报告'), '满载寻优报告.pdf')
})

test('默认名已经是 .pdf 时不再叠加后缀', () => {
  assert.equal(reportFileName('', '满载寻优报告.pdf'), '满载寻优报告.pdf')
})

test('超长名字截断到上限，且不留下尾随空格/点', () => {
  const long = '缁'.repeat(REPORT_NAME_MAX + 20)
  const trimmed = sanitizeReportName(long)
  assert.equal(trimmed.length, REPORT_NAME_MAX)
  assert.equal(trimmed.endsWith(' '), false)
  // 截断后如果末尾正好是空格，必须一起裁掉，否则文件名末尾带空格。
  const withSpace = `${'a'.repeat(REPORT_NAME_MAX - 1)} b`
  assert.equal(sanitizeReportName(withSpace).endsWith(' '), false)
})

test('请求体：没填名字时一个字段都不多（老调用方字节不变）', () => {
  const body = buildFullLoadPdfBody({ result_id: 'r-1' }, '箱单.xlsx')
  assert.equal('report_name' in body, false)
  const eng = buildEngineeringPdfBody({ plan_hash: 'h' })
  assert.equal('report_name' in eng, false)
})

test('请求体：填了名字才带上，且已清理', () => {
  const body = buildFullLoadPdfBody({ result_id: 'r-1' }, null, null, '示例机械/3柜')
  assert.equal(body.report_name, '示例机械_3柜')
  const eng = buildEngineeringPdfBody({ plan_hash: 'h' }, null, null, '示例机械 装柜报告.pdf')
  assert.equal(eng.report_name, '示例机械 装柜报告')
})

test('请求体：只有标点的名字等同于没填', () => {
  const body = buildFullLoadPdfBody({ result_id: 'r-1' }, null, null, '...')
  assert.equal('report_name' in body, false)
})

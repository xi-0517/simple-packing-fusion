/**
 * 「报告名称」输入框 —— 导出前给文件起个自己的名字。
 *
 * 三个面板（满载寻优 / 人工装柜 3D / 物理实验室）共用同一个控件，是为了让
 * "名字在哪改、改了会怎样"在三处说同一句话：
 *   · 留空 → 用系统默认名（占位符里就写出来，用户不用点开才知道）；
 *   · 填了 → 就是下载下来的文件名，并印进报告；
 *   · 后缀 `.pdf` 由系统加，用户自己敲会被剥掉，不会出现 `xx.pdf.pdf`。
 *
 * 这里**不做校验报错**：名字只是给人看的，填什么都该能导出。真正的清理在
 * `sanitizeReportName()`（即时）与后端 `_clean_report_name()`（权威）里。
 */

import { Input, Tooltip, Typography } from 'antd'
import { REPORT_NAME_MAX, reportFileName, sanitizeReportName } from '../api/reportNaming'

const { Text } = Typography

type Props = {
  value: string
  onChange: (value: string) => void
  /** 留空时会用的系统默认名（不带 .pdf 也可以）。 */
  fallback: string
  /** 可选：这一组导出的补充说明，例如"三份报告共用这个名字"。 */
  hint?: string
  testId?: string
  /** 紧凑模式：放进按钮工具条时用，不显示标签文字。 */
  compact?: boolean
}

export default function ReportNameField({
  value, onChange, fallback, hint, testId, compact = false,
}: Props) {
  const defaultName = reportFileName('', fallback)
  const preview = reportFileName(value, fallback)
  const cleaned = sanitizeReportName(value)
  const changed = Boolean(cleaned) && cleaned !== value.trim().replace(/\.pdf$/i, '')

  return (
    <div
      data-testid={testId ? `${testId}-field` : undefined}
      style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}
    >
      {!compact && (
        <Text type="secondary" style={{ fontSize: 12, whiteSpace: 'nowrap' }}>报告名称</Text>
      )}
      <Tooltip
        title={`留空则用系统默认名「${defaultName}」。填了它就是这个文件名，并会印在报告里；.pdf 后缀由系统添加。`}
      >
        <Input
          size="small"
          allowClear
          maxLength={REPORT_NAME_MAX}
          style={{ width: compact ? 180 : 240 }}
          placeholder={`默认：${defaultName}`}
          value={value}
          data-testid={testId}
          onChange={(event) => onChange(event.target.value)}
        />
      </Tooltip>
      <Text type="secondary" style={{ fontSize: 11 }} data-testid={testId ? `${testId}-preview` : undefined}>
        {cleaned ? `将保存为 ${preview}` : `将保存为 ${defaultName}`}
        {changed ? '（非法字符已替换）' : ''}
        {hint ? ` · ${hint}` : ''}
      </Text>
    </div>
  )
}

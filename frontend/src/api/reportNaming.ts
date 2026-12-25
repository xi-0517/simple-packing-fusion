/**
 * 报告命名 —— 把用户填的名字变成能直接存盘的文件名。
 *
 * 为什么单独一个文件：这条规则要在**三处**同时成立——页面提示、请求体、
 * 浏览器下载的 `download` 属性。任何一处自己拼一遍，就会出现"屏幕显示的名字
 * 和存下来的文件不是一个"的情况，而用户是拿文件名去对归档的。
 *
 * 硬约束
 * ------
 * 1. **不改内容顺序**。只做"能不能当文件名"的清理：删控制字符、把路径分隔符
 *    和 Windows 保留字符换成下划线、压掉连续空白、去掉首尾的点与空格。
 * 2. **后缀由调用方唯一决定**。用户自己敲的 `.pdf` 要剥掉，否则会出现
 *    `xx.pdf.pdf`——这类文件名在邮件附件里一眼看着像重复发送。
 * 3. **空就是空**。只剩标点/下划线的名字视为"没填"，调用方必须回落到系统
 *    默认名，绝不拿 `___` 去覆盖上一份导出。
 *
 * 服务端 `_clean_report_name()` 是同一套规则的权威版本：浏览器这份只负责
 * 即时反馈，最终落盘的名字**以服务端为准**。
 */

/** 与后端 `REPORT_NAME_LIMIT` 对齐。再长的名字在文件管理器里会被截断成同一串前缀。 */
export const REPORT_NAME_MAX = 48

/** 文件名尾部由调用方拼 `.pdf`，这里只产出**不带后缀**的主干。 */
export function sanitizeReportName(raw: string | null | undefined): string {
  // 控制字符换成空格而不是直接删：用户从 Excel 单元格复制时经常带上换行，
  // 直接删会把「示例机械\n3柜」粘成「示例机械3柜」，改成空格才读得出是两个词。
  let name = (raw ?? '').replace(/[\u0000-\u001f\u007f]/g, ' ')
  name = name.replace(/[\\/:*?"<>|]/g, '_')
  name = name.replace(/\s+/g, ' ')
  // 用户自己敲的后缀可能是 .pdf / .PDF / .pdf.pdf：一直剥到不是后缀为止。
  while (/\.pdf$/i.test(name)) name = name.replace(/\.pdf$/i, '')
  name = name.replace(/^[ .]+|[ .]+$/g, '').slice(0, REPORT_NAME_MAX)
  name = name.replace(/^[ .]+|[ .]+$/g, '')
  // 只剩标点、下划线、空格 → 视为没填（与后端同一条判定）。
  return /[\p{L}\p{N}]/u.test(name) ? name : ''
}

/**
 * 浏览器侧的文件名：有用户命名就用它，否则用调用方给的默认名。
 *
 * 只在拿不到服务端 `Content-Disposition` 时兜底用；正常路径下浏览器读的是
 * 响应头，所以**两边必须给出一致的名字**——不一致时以响应头为准，但用户会
 * 在两次导出里看到两个名字，等于没实现这个功能。
 */
export function reportFileName(name: string | null | undefined, fallback: string): string {
  const base = sanitizeReportName(name)
  if (base) return `${base}.pdf`
  const safeFallback = (fallback || '报告').trim()
  return safeFallback.toLowerCase().endsWith('.pdf') ? safeFallback : `${safeFallback}.pdf`
}

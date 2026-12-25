/**
 * Decide how to invoke Node's test runner for this project.
 *
 * Why this exists
 * ---------------
 * The frontend unit tests are written in TypeScript and run by Node's built-in
 * test runner using Node's own type stripping. Type stripping is only unflagged
 * from **Node 23.6** onwards; on Node 22.6-23.5 it needs
 * `--experimental-strip-types`; below 22.6 it does not exist at all.
 *
 * The README used to claim support for Node 20.19+/22.12+ while `npm test` ran
 * `node --test "tests/**\/*.test.ts"` with no flag, so on Node 22.16 it died with
 * `ERR_UNKNOWN_FILE_EXTENSION` -- a declared-supported environment failing for a
 * reason that looks like a code regression.
 *
 * This module is deliberately **plain JavaScript (.mjs), not TypeScript**: it has
 * to be loadable by the very Node versions it is deciding about, including ones
 * that cannot strip types at all. Types are documented with JSDoc instead.
 *
 * Keeping the decision in a pure function makes it testable on one Node version
 * (see tests/test-command.test.ts).
 */

/** Lowest Node that can strip types, with a flag. @type {[number, number]} */
export const MIN_NODE_WITH_FLAG = [22, 6]

/** Lowest Node that strips types without a flag. @type {[number, number]} */
export const MIN_NODE_WITHOUT_FLAG = [23, 6]

/**
 * Parse "v24.21.0", "22.16.0", "20.19.1" into numeric parts.
 *
 * A missing patch component is treated as 0, so the threshold constants
 * ("22.6") are usable as version strings too.
 *
 * @param {string} version
 * @returns {{major: number, minor: number, patch: number} | null}
 */
export function parseNodeVersion(version) {
  const match = /^v?(\d+)\.(\d+)(?:\.(\d+))?/.exec(String(version ?? '').trim())
  if (!match) return null
  return { major: Number(match[1]), minor: Number(match[2]), patch: Number(match[3] ?? 0) }
}

/**
 * @param {{major: number, minor: number}} version
 * @param {[number, number]} bound
 * @returns {boolean}
 */
function atLeast(version, bound) {
  return version.major > bound[0] || (version.major === bound[0] && version.minor >= bound[1])
}

/**
 * Build the test runner invocation for a Node version string.
 *
 * @param {string} version  `process.versions.node`, e.g. "24.21.0"
 * @param {string} [testGlob]  test file pattern, relative to the frontend directory
 * @returns {{args: string[] | null, error: string | null}}
 */
export function testPlanFor(version, testGlob = 'tests/**/*.test.ts') {
  const parsed = parseNodeVersion(version)
  if (!parsed) {
    return { args: null, error: `无法解析 Node 版本字符串：${JSON.stringify(version)}` }
  }

  if (atLeast(parsed, MIN_NODE_WITHOUT_FLAG)) {
    return { args: ['--test', testGlob], error: null }
  }
  if (atLeast(parsed, MIN_NODE_WITH_FLAG)) {
    return { args: ['--experimental-strip-types', '--test', testGlob], error: null }
  }
  return {
    args: null,
    error: [
      `前端单元测试需要 Node >= ${MIN_NODE_WITH_FLAG.join('.')}（用 --experimental-strip-types 运行 TypeScript），`,
      `推荐 Node >= ${MIN_NODE_WITHOUT_FLAG.join('.')}（无需额外参数）。`,
      `当前 Node 为 ${version}。`,
      '这不是代码回归：请升级 Node，或改用 npm run build / npx tsc -b 做质量检查。',
    ].join(' '),
  }
}

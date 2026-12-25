/**
 * Frontend test launcher.
 *
 * Chooses the right Node test-runner flags for the running Node version and
 * fails with an actionable message instead of `ERR_UNKNOWN_FILE_EXTENSION`.
 * See scripts/test-command.mjs for the decision table.
 *
 * The child process inherits stdio on purpose: piping another program's output
 * is blocked in some confined environments, and inherited output is what a
 * developer wants to read anyway.
 */

import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'

import { testPlanFor } from './test-command.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const frontendRoot = resolve(here, '..')

const plan = testPlanFor(process.versions.node)

if (plan.error) {
  process.stderr.write(`\n[前端单元测试无法在当前 Node 版本运行]\n${plan.error}\n\n`)
  process.exit(1)
}

const child = spawn(process.execPath, plan.args, { cwd: frontendRoot, stdio: 'inherit' })
child.on('exit', (code, signal) => {
  if (signal) {
    process.stderr.write(`\n测试进程被信号中断: ${signal}\n`)
    process.exit(1)
  }
  process.exit(code ?? 1)
})
child.on('error', (error) => {
  process.stderr.write(`\n无法启动测试进程: ${error.message}\n`)
  process.exit(1)
})

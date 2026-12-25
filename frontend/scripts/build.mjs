#!/usr/bin/env node
/**
 * Production build wrapper.
 *
 * Why this exists: on some Windows hosts esbuild fails at the very end of a
 * successful build with
 *
 *     [vite:esbuild-transpile] remove C:\...\Temp\esbuild-...: Access is denied
 *
 * esbuild extracts a copy of its platform binary into the OS temp directory and
 * deletes it when the build ends. Antivirus scanning, a restricted %TEMP% ACL, or
 * the copy still being held open makes that delete fail, which aborts the build
 * even though every module was already transformed.
 *
 * Two mitigations, both safe on any OS:
 *   1. put TEMP/TMP inside the project (frontend/.vite-tmp, gitignored), where the
 *      build user certainly has write/delete rights;
 *   2. when the installed platform binary is present, hand esbuild
 *      ESBUILD_BINARY_PATH so it uses it directly and never extracts/deletes a
 *      temporary copy at all.
 *
 * The build itself is unchanged: `tsc -b`, then `vite build`.
 */

import { spawnSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdirSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const frontend = resolve(here, '..')
const repo = resolve(frontend, '..')

const tempDir = join(frontend, '.vite-tmp')
mkdirSync(tempDir, { recursive: true })

const env = { ...process.env, TEMP: tempDir, TMP: tempDir }
const esbuildBinary = join(frontend, 'node_modules', '@esbuild', 'win32-x64', 'esbuild.exe')
if (process.platform === 'win32' && existsSync(esbuildBinary)) {
  env.ESBUILD_BINARY_PATH = esbuildBinary
}

function run(modulePath, args) {
  const result = spawnSync(process.execPath, [modulePath, ...args], {
    cwd: frontend,
    env,
    stdio: 'inherit',
  })
  if (result.error) {
    console.error(`[build] could not start ${modulePath}: ${result.error.message}`)
    process.exit(1)
  }
  if (result.status !== 0) {
    process.exit(result.status ?? 1)
  }
}

run(join(frontend, 'node_modules', 'typescript', 'bin', 'tsc'), ['-b'])
run(join(frontend, 'node_modules', 'vite', 'bin', 'vite.js'), ['build'])

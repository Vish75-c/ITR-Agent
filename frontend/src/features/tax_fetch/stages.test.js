// node --test src/   (Node's built-in runner; no extra packages)
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { STAGES, stageTimes } from './stages.js'

const at = (s) => new Date(Date.UTC(2026, 10, 27, 10, 0, s)).toISOString()

test('stages follow the plan order', () => {
  assert.deepEqual(STAGES.map((s) => s.label),
    ['Queued', 'Logging in', 'Opening', 'CAPTCHA', 'Downloading', 'Checking', 'Done'])
})

test('time per stage adds up across repeated stages', () => {
  const run = {
    created_at: at(0), started_at: at(2), finished_at: at(20),
    steps: [
      { step: 'start', created_at: at(2) },      // logging in 2 -> 4
      { step: 'login', created_at: at(3) },
      { step: 'open_returns', created_at: at(4) }, // opening 4 -> 6
      { step: 'download', created_at: at(6) },   // downloading 6 -> 8
      { step: 'captcha', created_at: at(8) },    // captcha 8 -> 9
      { step: 'check', created_at: at(9) },      // checking 9 -> 10
      { step: 'download', created_at: at(10) },  // downloading 10 -> 18
      { step: 'saved', created_at: at(18) },     // checking 18 -> 20 (finished)
    ],
  }
  const t = stageTimes(run)
  assert.equal(t.queued, 2)
  assert.equal(t.logging_in, 2)
  assert.equal(t.opening, 2)
  assert.equal(t.captcha, 1)
  assert.equal(t.downloading, 10)
  assert.equal(t.checking, 3)
  assert.equal(Object.values(t).reduce((a, b) => a + b, 0), 20)
})

test('unknown steps are ignored and a queued run has no stage time', () => {
  const t = stageTimes({ created_at: at(0), started_at: null, finished_at: null, steps: [] })
  assert.ok(Object.values(t).every((v) => v === 0))
})

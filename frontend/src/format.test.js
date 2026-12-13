import test from 'node:test'
import assert from 'node:assert/strict'
import {
  formatBytes, formatTime, formatClock, shorten, shortId, sentence, actionLabel, resultLabel, resultTone,
  stepTitle, plainText, containerTone, parseChange, splitFindings, archivedOwner, ALERT_KINDS, kindsFromSetting, settingFromKinds, checkCommand, currentProblem, correctionFor } from './format.js'
import { parseTokenFromHash, captureToken, hashWithoutToken } from './token.js'

test('formatBytes', () => {
  assert.equal(formatBytes(0), '0 B')
  assert.equal(formatBytes(2048), '2.0 KB')
  assert.equal(formatBytes(5 * 1024 * 1024), '5.0 MB')
  for (const bad of [-1, undefined, NaN, 'x']) assert.equal(formatBytes(bad), '-')
})

test('time and text helpers', () => {
  assert.equal(formatTime('2026-12-06T10:15:30'), '2026-12-06 10:15:30')
  assert.equal(formatTime(null), '')
  assert.equal(formatClock('2026-12-06T16:47:28'), '16:47')
  assert.equal(formatClock(''), '')
  assert.equal(shorten('abcdef', 10), 'abcdef')
  assert.equal(shorten('abcdefghij', 5), 'abcd…')
  assert.equal(shorten(null, 5), '')
  assert.equal(sentence('failed to start'), 'Failed to start')
  assert.equal(sentence(null), '')
})

test('shortId', () => {
  assert.equal(shortId('sha256:4c2723012659591eff3c833d77cab7c0ef2f5d47812c17b04f9773ecdfdfe43d'), '4c2723012659')
  assert.equal(shortId('test1'), 'test1')
  assert.equal(shortId('sh app.sh'), 'sh app.sh')
})

test('labels for recovery actions and results', () => {
  assert.equal(actionLabel('rollback'), 'Roll back to last working image')
  assert.equal(actionLabel('some_new_action'), 'Some new action')
  assert.equal(resultLabel('gave_up'), 'Manual fix needed')
  assert.equal(resultLabel('weird'), 'Weird')
  assert.equal(resultTone('recovered'), 'run')
  assert.equal(resultTone('gave_up'), 'fail')
  assert.equal(resultTone('suggested'), 'fix')
  assert.equal(resultTone('nope'), 'idle')
})

test('stepTitle names rows by what they record', () => {
  assert.equal(stepTitle({ action: 'rollback', result: 'ok' }), 'Roll back to last working image')
  assert.equal(stepTitle({ action: 'rollback', result: 'recovered' }), 'Recovery confirmed')
  assert.equal(stepTitle({ action: 'incident', result: 'gave_up' }), 'Alert for manual fix')
  assert.equal(stepTitle({ action: 'restart', result: 'suggested' }), 'Restart container (suggested)')
  assert.equal(stepTitle({ action: 'restart', result: 'failed' }), 'Restart container')
})

test('plainText removes emoji and keeps the words', () => {
  assert.equal(plainText('\u2705 DockerSentinel: web recovered'), 'DockerSentinel: web recovered')
  assert.equal(plainText('\u{1F534} web crashed \u26A0\uFE0F twice'), 'web crashed twice')
  assert.equal(plainText('\u{1F198} DockerSentinel'), 'DockerSentinel')
  assert.equal(plainText('plain text, 100% fine: a -> b'), 'plain text, 100% fine: a -> b')
  assert.equal(plainText(null), '')
  assert.equal(plainText('caf\u00e9 \u2014 na\u00efve'), 'caf\u00e9 \u2014 na\u00efve')
})

const NOW = Date.parse('2026-12-06T16:50:00')
const box = (over) => ({ name: 'web', state: 'running', health: '', exit_code: null, archived: false, created: 0, ...over })

test('containerTone: running containers', () => {
  assert.deepEqual(containerTone(box(), null, null, NOW), { tone: 'run', lamp: 'Running' })
  assert.equal(containerTone(box({ health: 'unhealthy' }), null, null, NOW).tone, 'fail')
  assert.equal(containerTone(box({ health: 'starting' }), null, null, NOW).lamp, 'Starting')
})

test('containerTone: just repaired shows Recovering for two minutes only', () => {
  const recent = { result: 'ok', at: '2026-12-06T16:49:00' }
  const old = { result: 'ok', at: '2026-12-06T16:40:00' }
  assert.equal(containerTone(box(), null, recent, NOW).lamp, 'Recovering')
  assert.equal(containerTone(box(), null, old, NOW).lamp, 'Running')
  assert.equal(containerTone(box(), null, { result: 'recovered', at: '2026-12-06T16:49:30' }, NOW).lamp, 'Running')
})

test('containerTone: stopped containers', () => {
  assert.deepEqual(containerTone(box({ state: 'exited', exit_code: 0 }), null, null, NOW), { tone: 'idle', lamp: 'Stopped' })
  assert.equal(containerTone(box({ state: 'exited', exit_code: 143 }), null, null, NOW).lamp, 'Stopped')
  assert.equal(containerTone(box({ state: 'exited', exit_code: null }), null, null, NOW).lamp, 'Stopped')
  assert.deepEqual(containerTone(box({ state: 'exited', exit_code: 137 }), null, null, NOW), { tone: 'fail', lamp: 'Failed' })
  assert.equal(containerTone(box({ state: 'exited', exit_code: 137 }), null, { result: 'gave_up', at: 'x' }, NOW).lamp, 'Needs a person')
  assert.equal(containerTone(box({ state: 'dead' }), null, null, NOW).tone, 'fail')
  assert.equal(containerTone(box({ state: 'restarting' }), null, null, NOW).tone, 'fix')
  assert.equal(containerTone(box({ state: 'paused' }), null, null, NOW).lamp, 'Paused')
  assert.equal(containerTone(box({ state: '' }), null, null, NOW).lamp, 'Unknown')
})

test('containerTone: created containers fail only when they never managed to start', () => {
  const created = Date.parse('2026-12-06T16:40:00') / 1000
  const ticket = { trigger: 'failed to start', detected_at: '2026-12-06T16:47:28' }
  assert.deepEqual(containerTone(box({ state: 'created', created }), ticket, null, NOW), { tone: 'fail', lamp: 'Failed to start' })
  assert.equal(containerTone(box({ state: 'created', created }), null, null, NOW).lamp, 'Created')
  assert.equal(containerTone(box({ state: 'created', created }), { trigger: 'crashed', detected_at: ticket.detected_at }, null, NOW).lamp, 'Created')
  // a ticket from BEFORE this container was made belongs to an older container with the same name
  const newer = Date.parse('2026-12-06T16:49:00') / 1000
  assert.equal(containerTone(box({ state: 'created', created: newer }), ticket, null, NOW).lamp, 'Created')
})

test('containerTone: kept containers are quarantined whatever their state', () => {
  assert.equal(containerTone(box({ archived: true, state: 'exited', exit_code: 1 }), null, null, NOW).lamp, 'Quarantined')
})

test('parseChange: the known sentence shapes', () => {
  assert.deepEqual(parseChange("The start command changed from 'sh app.sh' to 'python app.py'."),
    { item: 'Start command', before: 'sh app.sh', now: 'python app.py' })
  assert.deepEqual(parseChange('Dockerfile step REMOVED:  COPY app.sh .'), { item: 'Dockerfile step', before: 'COPY app.sh .', now: 'removed' })
  assert.deepEqual(parseChange('Dockerfile step added:  COPY . .'), { item: 'Dockerfile step', before: 'none', now: 'COPY . .' })
  const image = parseChange("image.name changed: 'sha256:4c2723012659591eff3c833d77cab7c0ef2f5d47812c17b04f9773ecdfdfe43d' -> 'test1'.")
  assert.deepEqual(image, { item: 'Image name', before: '4c2723012659', now: 'test1' })
  assert.equal(parseChange('env.DEBUG changed: \'hash:aa\' -> \'hash:bb\'.').item, 'Env DEBUG')
})

test('parseChange: anything else stays readable', () => {
  assert.deepEqual(parseChange('Something odd happened.'), { item: 'Change', before: '', now: 'Something odd happened.' })
  assert.deepEqual(parseChange(null), { item: 'Change', before: '', now: '' })
})

test('splitFindings', () => {
  const change = { cause: 'It worked at 2026-12-06 16:20. Since then 1 setting changed:', details: ['x'] }
  const why = { cause: 'No python', fix: 'Add it', command: '' }
  assert.deepEqual(splitFindings([why, change]), { change, others: [why] })
  assert.deepEqual(splitFindings([why]), { change: null, others: [why] })
  assert.deepEqual(splitFindings(undefined), { change: null, others: [] })
  assert.equal(splitFindings([{ cause: 'other', details: ['y'] }]).change, null)
})

test('archivedOwner', () => {
  assert.equal(archivedOwner('web-failed-20261206-101530'), 'web')
  assert.equal(archivedOwner('web-previous-20261206-101530-2'), 'web')
  for (const name of ['web', 'my-failed-app', 'web-failed-2026', '', null]) assert.equal(archivedOwner(name), null)
})

test('alert kinds round trip through the setting text', () => {
  const all = ALERT_KINDS.map((row) => row[0])
  assert.deepEqual(kindsFromSetting(''), all)
  assert.deepEqual(kindsFromSetting(undefined), all)
  assert.deepEqual(kindsFromSetting('none'), [])
  assert.deepEqual(kindsFromSetting('recovered, failed'), ['failed', 'recovered'])
  assert.deepEqual(kindsFromSetting('bogus,failed'), ['failed'])
  assert.equal(settingFromKinds(all), '')
  assert.equal(settingFromKinds([]), 'none')
  assert.equal(settingFromKinds(['recovered', 'failed']), 'failed,recovered')
  for (const setting of ['', 'none', 'failed', 'failed,cannot_recover']) assert.equal(settingFromKinds(kindsFromSetting(setting)), setting)
})

test('checkCommand', () => {
  assert.equal(checkCommand('myapp:2', 'web', true, false), 'sentinel try-image myapp:2 --container web --replace')
  assert.equal(checkCommand('myapp:2', '', true, false), 'sentinel try-image myapp:2')
  assert.equal(checkCommand('', '', false, false), 'sentinel try-image IMAGE')
  assert.equal(checkCommand('job:1', 'j', false, true), 'sentinel try-image job:1 --container j --one-shot')
})

test('parseTokenFromHash', () => {
  assert.equal(parseTokenFromHash('#token=abc123'), 'abc123')
  assert.equal(parseTokenFromHash('#/token=abc'), 'abc')
  assert.equal(parseTokenFromHash('#x=1&token=a%2Fb'), 'a/b')
  assert.equal(parseTokenFromHash('#/containers'), '')
  assert.equal(parseTokenFromHash(''), '')
  assert.equal(parseTokenFromHash(undefined), '')
  assert.equal(parseTokenFromHash('#token=%E0%A4%A'), '')
})

function fakeWindow(hash, stored) {
  const store = new Map(stored ? [['sentinel-token', stored]] : [])
  const calls = []
  return {
    location: { hash, pathname: '/', search: '' },
    sessionStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) },
    history: { replaceState: (...args) => calls.push(args) },
    calls,
  }
}

test('captureToken saves the token and hides it from the address bar', () => {
  const win = fakeWindow('#token=secret')
  assert.equal(captureToken(win), 'secret')
  assert.equal(win.calls[0][2], '/#/')
})

test('captureToken reuses the saved token after a reload', () => {
  const win = fakeWindow('#/settings', 'saved')
  assert.equal(captureToken(win), 'saved')
  assert.equal(win.calls.length, 0)
})

test('captureToken without any token gives an empty string', () => {
  assert.equal(captureToken(fakeWindow('')), '')
})

test('hashWithoutToken keeps the page', () => {
  assert.equal(hashWithoutToken('#token=abc'), '#/')
  assert.equal(hashWithoutToken('#/reports/38&token=abc'), '#/reports/38')
  assert.equal(hashWithoutToken('#token=abc&/settings'), '#/settings')
  assert.equal(hashWithoutToken(''), '#/')
})

test('captureToken keeps the requested page in the address', () => {
  const win = fakeWindow('#/settings&token=secret')
  assert.equal(captureToken(win), 'secret')
  assert.equal(win.calls[0][2], '/#/settings')
})

test('currentProblem keeps old actions and solved problems off a container', () => {
  const box = { name: 'web', last_good: '2026-01-01T10:00:00' }
  const ticket = { detected_at: '2026-01-01T10:05:00' }
  const old = { container: 'web', result: 'gave_up', at: '2026-01-01T09:00:00' }
  const now = { container: 'web', result: 'gave_up', at: '2026-01-01T10:05:01' }
  assert.deepEqual(currentProblem(box, ticket, [old]), { ticket, step: null })
  assert.deepEqual(currentProblem(box, ticket, [now, old]), { ticket, step: now })

  const later = { name: 'web', last_good: '2026-01-01T10:10:00' }
  assert.deepEqual(currentProblem(later, ticket, [now]), { ticket: null, step: null })
  const fixed = { ...now, result: 'recovered' }
  assert.deepEqual(currentProblem(later, ticket, [fixed]), { ticket, step: fixed })
})

test('correctionFor only offers a correction made for this problem', () => {
  const ticket = { container_name: 'web', detected_at: '2026-01-01T10:00:00' }
  const old = { id: 1, container: 'web', at: '2026-01-01T09:00:00' }
  const now = { id: 2, container: 'web', at: '2026-01-01T10:00:01' }
  assert.equal(correctionFor(ticket, [old]), null)
  assert.equal(correctionFor(ticket, [now]), now)
  assert.equal(correctionFor(null, [now]), null)
})

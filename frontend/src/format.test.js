import test from 'node:test'
import assert from 'node:assert/strict'
import { formatBytes, formatTime, shorten, toneOf, describeCode } from './format.js'
import { parseTokenFromHash, captureToken, hashWithoutToken } from './token.js'

test('formatBytes', () => {
  assert.equal(formatBytes(0), '0 B')
  assert.equal(formatBytes(2048), '2.0 KB')
  assert.equal(formatBytes(5 * 1024 * 1024), '5.0 MB')
  assert.equal(formatBytes(-1), '-')
  assert.equal(formatBytes(undefined), '-')
  assert.equal(formatBytes(NaN), '-')
})

test('formatTime and shorten', () => {
  assert.equal(formatTime('2026-12-06T10:15:30'), '2026-12-06 10:15:30')
  assert.equal(formatTime(null), '')
  assert.equal(shorten('abcdef', 10), 'abcdef')
  assert.equal(shorten('abcdefghij', 5), 'abcd…')
  assert.equal(shorten(null, 5), '')
})

test('toneOf and describeCode', () => {
  assert.equal(toneOf('running'), 'good')
  assert.equal(toneOf('gave_up'), 'bad')
  assert.equal(toneOf('suggested'), 'wait')
  assert.equal(toneOf('whatever'), 'neutral')
  assert.equal(describeCode('rollback'), 'Roll back to last good image')
  assert.equal(describeCode('unknown_code'), 'unknown_code')
})

test('parseTokenFromHash', () => {
  assert.equal(parseTokenFromHash('#token=abc123'), 'abc123')
  assert.equal(parseTokenFromHash('#/token=abc'), 'abc')
  assert.equal(parseTokenFromHash('#x=1&token=a%2Fb'), 'a/b')
  assert.equal(parseTokenFromHash('#/dashboard'), '')
  assert.equal(parseTokenFromHash(''), '')
  assert.equal(parseTokenFromHash(undefined), '')
  assert.equal(parseTokenFromHash('#token=%E0%A4%A'), '')   // broken escape: ignored, no crash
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
  assert.equal(win.calls.length, 1)
  assert.equal(win.calls[0][2], '/#/')
})

test('captureToken reuses the saved token after a reload', () => {
  const win = fakeWindow('#/dashboard', 'saved')
  assert.equal(captureToken(win), 'saved')
  assert.equal(win.calls.length, 0)
})

test('captureToken without any token gives an empty string', () => {
  assert.equal(captureToken(fakeWindow('')), '')
})

test('hashWithoutToken keeps the page', () => {
  assert.equal(hashWithoutToken('#token=abc'), '#/')
  assert.equal(hashWithoutToken('#/tickets&token=abc'), '#/tickets')
  assert.equal(hashWithoutToken('#token=abc&/settings'), '#/settings')
  assert.equal(hashWithoutToken(''), '#/')
})

test('captureToken keeps the requested page in the address', () => {
  const win = fakeWindow('#/settings&token=secret')
  assert.equal(captureToken(win), 'secret')
  assert.equal(win.calls[0][2], '/#/settings')
})

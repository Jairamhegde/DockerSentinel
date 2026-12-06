// Small pure helpers for showing values. No browser APIs, so they are easy to test.

/** Turn a byte count into "12.3 KB" / "4.5 MB". */
export function formatBytes(bytes) {
  if (typeof bytes !== 'number' || !isFinite(bytes) || bytes < 0) return '-'
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB'
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB'
}

/** "2026-12-06T10:15:30" -> "2026-12-06 10:15:30" (empty text for a missing value). */
export function formatTime(text) {
  if (!text) return ''
  return String(text).replace('T', ' ')
}

/** Shorten long text for a table cell, adding "..." when it was cut. */
export function shorten(text, max) {
  const value = String(text == null ? '' : text)
  return value.length <= max ? value : value.slice(0, max - 1) + '…'
}

/** Which badge colour a container state or result word should get. */
export function toneOf(word) {
  const good = ['running', 'ok', 'recovered', 'healthy', 'active', 'connected']
  const bad = ['exited', 'dead', 'failed', 'unhealthy', 'gave_up', 'error', 'crashed', 'stopped']
  const wait = ['restarting', 'created', 'paused', 'starting', 'suggested', 'warning', 'invited']
  if (good.includes(word)) return 'good'
  if (bad.includes(word)) return 'bad'
  if (wait.includes(word)) return 'wait'
  return 'neutral'
}

/** Plain-English label for a recovery action or result code. */
export function describeCode(code) {
  const names = {
    restart: 'Restart',
    raise_memory: 'Raise memory limit',
    rollback: 'Roll back to last good image',
    retry_pull: 'Pull the image again',
    incident: 'Incident',
    ok: 'Worked',
    failed: 'Failed',
    recovered: 'Recovered',
    gave_up: 'Needs a human',
    suggested: 'Suggested only',
  }
  return names[code] || code
}

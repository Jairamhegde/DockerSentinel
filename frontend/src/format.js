// Pure helpers for showing values and deciding how a container looks.
// No browser APIs and no React, so every rule here is covered by unit tests.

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

/** "2026-12-06T16:47:28" -> "16:47" (the clock part only). */
export function formatClock(text) {
  const match = /T(\d\d:\d\d)/.exec(String(text || ''))
  return match ? match[1] : ''
}

/** Shorten long text for a table cell, adding an ellipsis when it was cut. */
export function shorten(text, max) {
  const value = String(text == null ? '' : text)
  return value.length <= max ? value : value.slice(0, max - 1) + '…'
}

/** "sha256:4c2723012659591e..." -> "4c2723012659" (an image id as people read it). */
export function shortId(text) {
  const value = String(text == null ? '' : text)
  const match = /^(?:sha256:)?([0-9a-f]{12})[0-9a-f]{20,}$/.exec(value)
  return match ? match[1] : value
}

/** First letter upper case: "failed to start" -> "Failed to start". */
export function sentence(text) {
  const value = String(text == null ? '' : text)
  return value.charAt(0).toUpperCase() + value.slice(1)
}

// -- recovery vocabulary ------------------------------------------------------

const ACTIONS = {
  restart: 'Restart container',
  raise_memory: 'Raise memory limit',
  rollback: 'Roll back to last working image',
  fix_command: 'Fix the start command',
  retry_pull: 'Pull the image again',
  incident: 'Outcome',
}

const RESULTS = {
  ok: 'Done',
  failed: 'Failed',
  recovered: 'Recovered',
  gave_up: 'Manual fix needed',
  suggested: 'Suggested only',
}

/** Plain-English name of a recovery action code. */
export function actionLabel(code) {
  return ACTIONS[code] || sentence(String(code || '').replace(/_/g, ' '))
}

/** Plain-English name of a recovery result code. */
export function resultLabel(code) {
  return RESULTS[code] || sentence(String(code || '').replace(/_/g, ' '))
}

/**
 * The heading of one row in a report's "recovery steps": the action for a normal row,
 * and plainer words for the two rows that only record how it ended.
 */
export function stepTitle(step) {
  if (step.result === 'recovered') return 'Recovery confirmed'
  if (step.result === 'gave_up') return 'Alert for manual fix'
  if (step.result === 'suggested') return actionLabel(step.action) + ' (suggested)'
  return actionLabel(step.action)
}

/** Remove emoji and pictograph symbols from text before showing it (older alert text contains some). */
export function plainText(text) {
  return String(text == null ? '' : text)
    .replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}\u{200D}]/gu, '')
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/^\s+|\s+$/g, '')
}

/** Colour family of a result: good, bad, wait or neutral. */
export function resultTone(code) {
  if (code === 'ok' || code === 'recovered') return 'run'
  if (code === 'failed' || code === 'gave_up') return 'fail'
  if (code === 'suggested') return 'fix'
  return 'idle'
}

// -- which problem a container has now ----------------------------------------

/**
 * Pick what the Containers page should show for one container: { ticket, step }.
 *   ticket    the newest problem saved for it (or null)
 *   actions   recovery actions, newest first
 * An action only counts when it was recorded for this problem (not before it).
 * A problem is over, and both are null, once a later run worked without Sentinel's help.
 */
export function currentProblem(container, ticket, actions) {
  const step = actions.find((entry) => entry.container === container.name && (!ticket || entry.at >= ticket.detected_at)) || null
  const repaired = step && (step.result === 'ok' || step.result === 'recovered')
  if (ticket && !repaired && container.last_good && container.last_good > ticket.detected_at) {
    return { ticket: null, step: null }
  }
  return { ticket, step }
}

/** The tested correction that belongs to this problem (saved when or after it was found), or null. */
export function correctionFor(ticket, corrections) {
  if (!ticket) return null
  return corrections.find((item) => item.container === ticket.container_name && item.at >= ticket.detected_at) || null
}

// -- how a container looks on the Containers page -----------------------------

const RECOVERY_WINDOW_SECONDS = 120

/**
 * Decide the lamp of one container: { tone: run | fail | fix | idle, lamp: word }.
 *   container  one row of /api/containers
 *   ticket     the newest problem saved for it (or null)
 *   step       the newest recovery action for it (or null)
 *   nowMs      the current time in milliseconds
 * A running container that was just repaired shows "Recovering" until it has
 * proved itself; a stopped container is only "Failed" when it did not exit cleanly.
 */
export function containerTone(container, ticket, step, nowMs) {
  const state = container.state || ''
  if (container.archived) return { tone: 'idle', lamp: 'Quarantined' }

  const justRepaired = step && step.result === 'ok' && nowMs - Date.parse(step.at) < RECOVERY_WINDOW_SECONDS * 1000

  if (state === 'running') {
    if (container.health === 'unhealthy') return { tone: 'fail', lamp: 'Unhealthy' }
    if (justRepaired) return { tone: 'fix', lamp: 'Recovering' }
    if (container.health === 'starting') return { tone: 'fix', lamp: 'Starting' }
    return { tone: 'run', lamp: 'Running' }
  }
  if (state === 'restarting') return { tone: 'fix', lamp: 'Restarting' }

  const needsPerson = step && step.result === 'gave_up'
  if (state === 'exited') {
    const code = container.exit_code
    if (code === 0 || code === 143 || code == null) return { tone: 'idle', lamp: 'Stopped' }
    return { tone: 'fail', lamp: needsPerson ? 'Needs a person' : 'Failed' }
  }
  if (state === 'dead') return { tone: 'fail', lamp: 'Failed' }
  if (state === 'created') {
    const createdMs = container.created ? container.created * 1000 : 0
    const neverStarted = ticket && ticket.trigger === 'failed to start' && Date.parse(ticket.detected_at) >= createdMs - 5000
    if (neverStarted) return { tone: 'fail', lamp: needsPerson ? 'Needs a person' : 'Failed to start' }
    return { tone: 'idle', lamp: 'Created' }
  }
  return { tone: 'idle', lamp: sentence(state) || 'Unknown' }
}

// -- the "what changed" table of a recovery report -----------------------------

/**
 * Turn one sentence of a ticket's change list into a table row
 * { item, before, now }. Sentences that do not fit the known shapes become a
 * plain row: { item: 'Change', before: '', now: <the sentence> }.
 */
export function parseChange(line) {
  const text = String(line || '').trim()
  let match = /^The (.+?) changed from '(.*)' to '(.*)'\.?$/.exec(text)
  if (match) return { item: sentence(match[1]), before: shortId(match[2]), now: shortId(match[3]) }

  match = /^([\w.\-/]+) changed: '(.*)' -> '(.*)'\.?$/.exec(text)
  if (match) return { item: sentence(match[1].replace(/^(image|env|port|mount)\./, '$1 ').replace(/\./g, ' ')), before: shortId(match[2]), now: shortId(match[3]) }

  match = /^Dockerfile step REMOVED:\s+(.*)$/.exec(text)
  if (match) return { item: 'Dockerfile step', before: match[1].trim(), now: 'removed' }

  match = /^Dockerfile step added:\s+(.*)$/.exec(text)
  if (match) return { item: 'Dockerfile step', before: 'none', now: match[1].trim() }

  return { item: 'Change', before: '', now: text }
}

/**
 * Split a ticket's findings into the "what changed" finding (the one that has a
 * list of changes) and the others (the diagnosis).
 * Returns { change: finding | null, others: [findings] }.
 */
export function splitFindings(findings) {
  const list = Array.isArray(findings) ? findings : []
  const change = list.find((item) => Array.isArray(item.details) && item.details.length > 0 && /^It worked at /.test(item.cause)) || null
  return { change, others: list.filter((item) => item !== change) }
}

// -- kept containers ------------------------------------------------------------

/** "web-failed-20261206-101530" -> "web" (the container it was kept from), or null. */
export function archivedOwner(name) {
  const match = /^(.+)-(?:failed|previous)-\d{8}-\d{6}(?:-\d+)?$/.exec(String(name || ''))
  return match ? match[1] : null
}

// -- alerts -----------------------------------------------------------------------

/** The kinds of alert Sentinel can send, in the order the Settings page lists them. */
export const ALERT_KINDS = [
  ['failed', 'Container failed', 'crash, exit or failed start'],
  ['failed_again', 'Failed again', 'after a recovery'],
  ['recovered', 'Recovered', 'the fix worked'],
  ['cannot_recover', 'Manual fix needed', 'Sentinel stopped trying'],
  ['memory_leak', 'Possible memory leak', 'memory keeps growing'],
]

/** The setting text ("", "none" or "failed,recovered") -> the list of kinds that are on. */
export function kindsFromSetting(value) {
  const text = String(value == null ? '' : value).trim().toLowerCase()
  if (text === '') return ALERT_KINDS.map((row) => row[0])
  if (text === 'none') return []
  const wanted = text.split(',').map((part) => part.trim())
  return ALERT_KINDS.map((row) => row[0]).filter((key) => wanted.includes(key))
}

/** The list of kinds that are on -> the setting text to save. */
export function settingFromKinds(enabled) {
  const keys = ALERT_KINDS.map((row) => row[0]).filter((key) => enabled.includes(key))
  if (keys.length === ALERT_KINDS.length) return ''
  return keys.length === 0 ? 'none' : keys.join(',')
}

// -- pre-deploy check -----------------------------------------------------------------

/** The terminal command that does the same as the Pre-deploy check form. */
export function checkCommand(image, container, replace, oneShot) {
  let text = 'sentinel try-image ' + (image || 'IMAGE')
  if (container) text += ' --container ' + container
  if (oneShot) text += ' --one-shot'
  if (replace && container) text += ' --replace'
  return text
}

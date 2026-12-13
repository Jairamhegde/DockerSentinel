// "Apply fix to source" next to a suggested fix: one click changes the Dockerfile or compose file.
// The server backs up the file, builds, tests on a copy and puts the file back if that fails.

import { useState } from 'react'
import { get, post } from './api.js'
import { ActionButton, Field, Notice } from './components.jsx'
import { correctionFor } from './format.js'
import { LIVE_MS, useAction, usePolling } from './hooks.js'

function Apply({ id }) {
  const poll = usePolling(() => get('/api/corrections/' + id), LIVE_MS, [id])
  const [folder, setFolder] = useState(null)
  const saver = useAction()
  const applier = useAction()
  const item = poll.data ? poll.data.correction : null
  if (!item || item.id !== id) return null

  const job = item.job
  const running = job && job.state === 'running'
  const ready = item.files.filter((file) => file.changes.length > 0)
  const file = ready.length === 1 ? ready[0] : null
  const typed = folder === null ? item.folder || item.suggested : folder

  const save = () =>
    saver.run(async () => {
      await post('/api/corrections/' + id + '/folder', { folder: typed })
      poll.reload()
      return ''
    })
  const apply = () =>
    applier.run(async () => {
      await post('/api/corrections/' + id + '/apply', { file: file.name, hash: file.hash, confirm: true })
      poll.reload()
      return ''
    })

  return (
    <div style={{ marginTop: 12 }}>
      <p className="mono small" style={{ wordBreak: 'break-all' }}>
        <del className="ink-fail">{item.wrong}</del> → <strong>{item.fixed}</strong>
      </p>

      {!item.folder ? (
        <div style={{ marginTop: 8 }}>
          <Field label="Source folder (asked once for this container)">
            <input className="input mono" value={typed} placeholder="/home/you/project" spellCheck={false} onChange={(event) => setFolder(event.target.value)} />
          </Field>
          <div style={{ marginTop: 8 }}>
            <ActionButton working={saver.working} disabled={typed.trim() === ''} onClick={save}>Use this folder</ActionButton>
          </div>
        </div>
      ) : file ? (
        <div style={{ marginTop: 8 }}>
          <ActionButton kind="primary" working={applier.working || running} onClick={apply}>Apply fix to source</ActionButton>
          <p className="small muted" style={{ marginTop: 6 }}>
            Changes {file.name} in {item.folder}. A backup is kept. A Dockerfile project is also rebuilt, tested and its container replaced.
          </p>
        </div>
      ) : (
        <p className="small muted" style={{ marginTop: 8 }}>
          This cannot be applied in one click{item.files[0] ? ': ' + item.files[0].problem : '.'} <a href={'#/fixes/' + id}>Open the source fix</a>
        </p>
      )}

      {job ? <Notice kind={job.state === 'failed' ? 'error' : job.state === 'done' ? 'ok' : 'info'}>{job.message}</Notice> : null}
      <Notice kind="error">{saver.error || applier.error}</Notice>
    </div>
  )
}

/** The one-click apply for this ticket's problem, or nothing when Sentinel has no tested correction for it. */
export default function QuickFix({ ticket }) {
  const poll = usePolling(() => get('/api/corrections'), LIVE_MS)
  const found = correctionFor(ticket, poll.data ? poll.data.corrections : [])
  return found ? <Apply id={found.id} /> : null
}

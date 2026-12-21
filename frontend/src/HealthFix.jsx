// One-click fix for a failing health check: edit the command or turn the check off.
// The server backs up the Dockerfile, builds, tests a copy and puts the file back if that fails.

import { useState } from 'react'
import { get, post } from './api.js'
import { ActionButton, Field, Notice } from './components.jsx'
import { LIVE_MS, useAction, usePolling } from './hooks.js'

export default function HealthFix({ id }) {
  const [folder, setFolder] = useState('')
  const [used, setUsed] = useState('')
  const [command, setCommand] = useState(null)
  const applier = useAction()
  const path = '/api/tickets/' + id + '/health-fix'
  const poll = usePolling(() => get(path + '?folder=' + encodeURIComponent(used)), LIVE_MS, [id, used])
  const view = poll.data
  if (!view) return <Notice kind="error">{poll.error}</Notice>

  const job = view.job
  const running = job && job.state === 'running'
  const typed = command === null ? view.suggested : command
  const apply = (value) =>
    applier.run(async () => {
      await post(path, { folder: used, command: value, hash: view.hash, confirm: true })
      poll.reload()
      return ''
    })

  return (
    <div style={{ marginTop: 12 }}>
      <Field label="Project folder (the one with the Dockerfile)">
        <input className="input mono" value={folder} placeholder="/home/you/project" spellCheck={false} onChange={(event) => setFolder(event.target.value)} />
      </Field>
      <div style={{ marginTop: 8 }}>
        <ActionButton disabled={folder.trim() === ''} onClick={() => setUsed(folder.trim())}>Show the fix</ActionButton>
      </div>

      {view.line ? (
        <div style={{ marginTop: 12 }}>
          <p className="mono small" style={{ wordBreak: 'break-all' }}>{view.line}</p>
          <Field label="New health check command">
            <input className="input mono" value={typed} placeholder="wget -q --spider http://127.0.0.1:8080/ || exit 1" spellCheck={false} onChange={(event) => setCommand(event.target.value)} />
          </Field>
          <div style={{ marginTop: 8, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <ActionButton kind="primary" working={applier.working || running} disabled={typed.trim() === ''} onClick={() => apply(typed)}>Apply this check</ActionButton>
            <ActionButton working={applier.working || running} onClick={() => apply('')}>Turn the health check off</ActionButton>
          </div>
          <p className="small muted" style={{ marginTop: 6 }}>Changes one line of the Dockerfile. A backup is kept. The image is rebuilt and tested before the container is replaced.</p>
        </div>
      ) : null}

      {job ? <Notice kind={job.state === 'failed' ? 'error' : job.state === 'done' ? 'ok' : 'info'}>{job.message}</Notice> : null}
      <Notice kind="error">{view.problem || applier.error}</Notice>
    </div>
  )
}

// One-click fix for a missing variable or file: adds an ENV or COPY line to the user's Dockerfile.
// The server backs up the file, builds, tests a copy and puts the file back if that fails.

import { useState } from 'react'
import { get, post } from './api.js'
import { ActionButton, Field, Notice } from './components.jsx'
import { LIVE_MS, useAction, usePolling } from './hooks.js'

export default function SourceAdd({ id }) {
  const [folder, setFolder] = useState('')
  const [used, setUsed] = useState('')
  const [value, setValue] = useState('')
  const applier = useAction()
  const path = '/api/tickets/' + id + '/source-add'
  const poll = usePolling(() => get(path + '?folder=' + encodeURIComponent(used)), LIVE_MS, [id, used])
  const view = poll.data
  if (!view || !view.kind) return <Notice kind="error">{poll.error}</Notice>

  const env = view.kind === 'env'
  const job = view.job
  const running = job && job.state === 'running'
  const apply = () =>
    applier.run(async () => {
      await post(path, { folder: used, value, hash: view.hash, confirm: true })
      setValue('')
      poll.reload()
      return ''
    })

  return (
    <div style={{ marginTop: 12 }}>
      <p style={{ fontWeight: 700 }}>
        {env ? 'One-click fix: set ' + view.name + ' in your Dockerfile' : 'One-click fix: copy ' + view.name + ' into the image'}
      </p>
      <div style={{ marginTop: 8 }}>
        <Field label="Project folder (the one with the Dockerfile)">
          <input className="input mono" value={folder} placeholder="/home/you/project" spellCheck={false} onChange={(event) => setFolder(event.target.value)} />
        </Field>
      </div>
      <div style={{ marginTop: 8 }}>
        <ActionButton disabled={folder.trim() === ''} onClick={() => setUsed(folder.trim())}>Show the fix</ActionButton>
      </div>

      {view.hash ? (
        <div style={{ marginTop: 12 }}>
          {env ? (
            <Field label={'Value of ' + view.name}>
              <input className="input mono" type="password" value={value} autoComplete="off" spellCheck={false} onChange={(event) => setValue(event.target.value)} />
            </Field>
          ) : (
            <p className="mono small" style={{ wordBreak: 'break-all' }}>+ {view.line}</p>
          )}
          <div style={{ marginTop: 8 }}>
            <ActionButton kind="primary" working={applier.working || running} disabled={env && value === ''} onClick={apply}>Apply fix to source</ActionButton>
          </div>
          <p className="small muted" style={{ marginTop: 6 }}>
            Changes the Dockerfile in {used}. A backup is kept. The image is rebuilt and tested before the container is replaced.
            {env ? ' The value is stored in plain text in the Dockerfile and the image, so do not commit or share a real password.' : ''}
          </p>
        </div>
      ) : null}

      {job ? <Notice kind={job.state === 'failed' ? 'error' : job.state === 'done' ? 'ok' : 'info'}>{job.message}</Notice> : null}
      <Notice kind="error">{view.problem || applier.error}</Notice>
    </div>
  )
}

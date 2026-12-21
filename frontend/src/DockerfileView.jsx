// The Dockerfile of the last good run next to the failing one, changed lines highlighted.

import { useState } from 'react'
import { get } from './api.js'
import { ActionButton, Field, Notice } from './components.jsx'
import { usePolling } from './hooks.js'

function Box({ title, rows, side }) {
  return (
    <div style={{ flex: '1 1 260px', minWidth: 0, border: '1px solid var(--line)', borderRadius: 8, overflow: 'hidden' }}>
      <div style={{ fontWeight: 700, padding: '8px 12px', borderBottom: '1px solid var(--line)' }}>{title}</div>
      <div className="mono small" style={{ padding: '6px 0' }}>
        {rows.map((row, index) => (
          <div key={index} title={row.note || ''} style={{ padding: '2px 12px', minHeight: '1.6em', whiteSpace: 'pre-wrap', wordBreak: 'break-all',
            background: row.changed && row[side] ? (side === 'before' ? '#FBE3E1' : '#DEF3E2') : 'transparent' }}>
            {row[side]}{side === 'after' && row.note ? '  (files changed)' : ''}
          </div>
        ))}
      </div>
    </div>
  )
}

export default function DockerfileView({ id }) {
  const [folder, setFolder] = useState('')
  const [used, setUsed] = useState('')
  const poll = usePolling(() => get('/api/tickets/' + id + '/dockerfiles?folder=' + encodeURIComponent(used)), 0, [id, used])
  const view = poll.data
  if (!view) return <Notice kind="error">{poll.error}</Notice>

  return (
    <div>
      {view.rows.length ? (
        <>
          <p className="muted small" style={{ marginBottom: 8 }}>
            Rebuilt from the images, so comments are not shown and values of ENV are hidden. {view.base}
          </p>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12 }}>
            <Box title={view.before_title} rows={view.rows} side="before" />
            <Box title="This run" rows={view.rows} side="after" />
          </div>
        </>
      ) : <p className="muted">{view.problem || 'There is no earlier working version to compare with.'}</p>}

      <div style={{ marginTop: 12 }}>
        <Field label="Also show the Dockerfile in your project folder">
          <input className="input mono" value={folder} placeholder="/home/you/project" spellCheck={false} onChange={(event) => setFolder(event.target.value)} />
        </Field>
        <div style={{ marginTop: 8 }}>
          <ActionButton disabled={folder.trim() === ''} onClick={() => setUsed(folder.trim())}>Show file</ActionButton>
        </div>
        {view.file ? <pre className="codebox" style={{ marginTop: 8 }}>{view.file}</pre> : null}
        <Notice kind="error">{view.file_problem}</Notice>
      </div>
    </div>
  )
}

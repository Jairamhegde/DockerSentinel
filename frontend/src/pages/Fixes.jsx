// Source fixes: start commands Sentinel corrected (or has a tested suggestion for), so the user can fix the source too.

import { useState } from 'react'
import { get, post } from '../api.js'
import { ActionButton, Card, CopyLine, Empty, Field, Lamp, LoadError, Loading, Notice } from '../components.jsx'
import { LIVE_MS, useAction, usePolling } from '../hooks.js'

/** The word and colour that say where a correction stands. */
function outcome(item) {
  return item.applied ? { tone: 'run', word: 'Container fixed' } : { tone: 'fix', word: 'Suggested fix' }
}

function Commands({ item }) {
  return (
    <p className="mono small" style={{ marginTop: 8, wordBreak: 'break-all' }}>
      <del className="ink-fail">{item.wrong}</del> → <strong>{item.fixed}</strong>
    </p>
  )
}

/** The source file with the lines that would change marked. */
function SourceView({ file }) {
  const marked = new Set(file.changes.map((change) => change.line))
  return (
    <pre className="codebox" style={{ maxHeight: 360, marginTop: 12 }}>
      {file.text.split('\n').map((line, index) => (
        <div key={index} style={marked.has(index + 1) ? { background: 'var(--accent)' } : undefined}>
          <span style={{ opacity: 0.5, display: 'inline-block', width: 34 }}>{index + 1}</span>
          {line}
        </div>
      ))}
    </pre>
  )
}

/** One source file: its text, the change it needs and the button that applies it. */
function SourceFile({ item, file, reload }) {
  const action = useAction()
  const running = item.job && item.job.state === 'running'

  const apply = () => {
    if (!window.confirm('Change ' + file.name + ', build a new image, test it and replace ' + item.container + '?\n\nThe old file and the old container are kept.')) return
    action.run(async () => {
      await post('/api/corrections/' + item.id + '/apply', { file: file.name, hash: file.hash, confirm: true })
      reload()
      return ''
    })
  }

  return (
    <Card title={file.name}>
      {file.changes.map((change) => (
        <pre key={change.line} className="mono small" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
          <div className="ink-fail">- {change.before}</div>
          <div className="ink-run">+ {change.after}</div>
        </pre>
      ))}
      {file.problem ? <p style={{ color: 'var(--ink-2)' }}>{file.problem}</p> : null}
      <SourceView file={file} />
      {file.changes.length > 0 ? (
        <div style={{ marginTop: 12 }}>
          <ActionButton kind="primary" working={action.working} disabled={running} onClick={apply}>Apply and rebuild</ActionButton>
        </div>
      ) : null}
      <Notice kind="error">{action.error}</Notice>
    </Card>
  )
}

/** One correction with its containers and source. */
function Detail({ id }) {
  const poll = usePolling(() => get('/api/corrections/' + id), 3000, LIVE_MS[id])
  const [folder, setFolder] = useState(null)
  const saver = useAction()
  const item = poll.data ? poll.data.correction : null

  if (!item) return poll.error ? <LoadError error={poll.error} /> : <Loading />

  const typed = folder === null ? item.folder || item.suggested : folder
  const save = () =>
    saver.run(async () => {
      await post('/api/corrections/' + item.id + '/folder', { folder: typed })
      poll.reload()
      return ''
    })
  const view = outcome(item)
  const job = item.job

  return (
    <>
      <p style={{ marginBottom: 12 }}><a href="#/fixes">← All source fixes</a></p>
      <Card title={item.container} sub={item.image} actions={<Lamp tone={view.tone}>{view.word}</Lamp>}>
        <p>{item.reason}</p>
        <Commands item={item} />
        <p className="small muted" style={{ marginTop: 8 }}>
          Container now: {item.status || item.state}
          {item.kept ? <> · the broken one is kept as <code>{item.kept}</code></> : null}
        </p>
        {item.kept ? <div style={{ marginTop: 8 }}><CopyLine text={'docker logs ' + item.kept} /></div> : null}
      </Card>

      {job ? <Notice kind={job.state === 'failed' ? 'error' : job.state === 'done' ? 'ok' : 'info'}>{job.message}</Notice> : null}

      <Card title="Your source" sub="The folder with the Dockerfile or compose file. Nothing is changed until you press Apply.">
        <Field label="Folder">
          <input className="input mono" value={typed} placeholder="/home/you/project" spellCheck={false} onChange={(event) => setFolder(event.target.value)} />
        </Field>
        <div style={{ marginTop: 10 }}>
          <ActionButton working={saver.working} disabled={typed.trim() === ''} onClick={save}>Show source</ActionButton>
        </div>
        <Notice kind="error">{saver.error}</Notice>
      </Card>

      {item.files.map((file) => <SourceFile key={file.name} item={item} file={file} reload={poll.reload} />)}
    </>
  )
}

/** Every correction. */
function List() {
  const poll = usePolling(() => get('/api/corrections'), LIVE_MS)
  if (!poll.data) return poll.error ? <LoadError error={poll.error} /> : <Loading />

  const items = poll.data.corrections
  if (items.length === 0) return <Empty>Nothing to fix. When Sentinel corrects a start command, it appears here.</Empty>

  return items.map((item) => {
    const view = outcome(item)
    return (
      <Card key={item.id} title={<a href={'#/fixes/' + item.id}>{item.container}</a>} sub={item.image} actions={<Lamp tone={view.tone}>{view.word}</Lamp>}>
        <Commands item={item} />
      </Card>
    )
  })
}

/** The source fixes page. */
export default function Fixes({ param }) {
  return (
    <div className="page">
      <h1 className="page-title" style={{ fontSize: 34, lineHeight: 1.15 }}>Source fixes</h1>
      <p className="page-lead" style={{ marginBottom: 20 }}>Sentinel fixes the container. Fix your source here so the next build stays fixed.</p>
      {/^\d+$/.test(param) ? <Detail id={param} /> : <List />}
    </div>
  )
}

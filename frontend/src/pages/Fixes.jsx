// Source fixes: start commands Sentinel corrected (or has a tested suggestion for), and nearby images it found for
// an image name that cannot be pulled. The user decides; nothing is changed until Apply or Use this image.

import { useState } from 'react'
import { get, post } from '../api.js'
import { ActionButton, Card, CopyLine, Empty, Field, Lamp, LoadError, Loading, Notice } from '../components.jsx'
import { LIVE_MS, useAction, usePolling } from '../hooks.js'
import SourceCheck, { TestResult } from './SourceCheck.jsx'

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


/** The word and colour for one suggestion of nearby images. */
function imageOutcome(item) {
  return item.status === 'applied' ? { tone: 'run', word: 'Image changed' } : { tone: 'fix', word: 'Choose an image' }
}

/** One suggested image: scores, notes, test result, the file change it needs and the button that uses it. */
function Candidate({ item, candidate, reload }) {
  const action = useAction()
  const running = item.job && item.job.state === 'running'
  const file = (candidate.files || []).find((entry) => entry.changes.length > 0)
  const done = item.status === 'applied'

  const use = () => {
    const where = file ? 'Change ' + file.name + ', ' : ''
    if (!window.confirm(where + 'pull ' + candidate.image + ' and use it for ' + item.container + '?\n\nThe old file and the old container are kept.')) return
    action.run(async () => {
      await post('/api/image-suggestions/' + item.id + '/choose', {
        image: candidate.image, file: file ? file.name : '', hash: file ? file.hash : '', confirm: true,
      })
      reload()
      return ''
    })
  }

  return (
    <Card
      title={candidate.image}
      sub={'Name match ' + candidate.name_score + '% · ' + (candidate.official ? 'official Docker image' : candidate.stars + ' stars')}
      actions={item.chosen === candidate.image ? <Lamp tone="run">Chosen</Lamp> : null}
    >
      {candidate.description ? <p className="small muted">{candidate.description}</p> : null}
      {candidate.name_note ? <Notice kind="info">{candidate.name_note}</Notice> : null}
      {candidate.tag_changed ? (
        <p className="small" style={{ marginTop: 8 }}>The tag was changed too (tag match {candidate.tag_score}%).</p>
      ) : null}
      {candidate.tag_note ? <Notice kind="info">{candidate.tag_note}</Notice> : null}
      {candidate.major_change ? <Notice kind="info">This is a different major version. Check that your app supports it.</Notice> : null}
      <TestResult test={candidate.test} />
      {file
        ? file.changes.map((change) => (
            <pre key={change.line} className="mono small" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
              <div className="ink-fail">- {change.before}</div>
              <div className="ink-run">+ {change.after}</div>
            </pre>
          ))
        : null}
      {!done ? (
        <div style={{ marginTop: 12 }}>
          <ActionButton kind="primary" working={action.working} disabled={running} onClick={use}>
            {file ? 'Change ' + file.name + ' and use this image' : 'Use this image'}
          </ActionButton>
        </div>
      ) : null}
      <Notice kind="error">{action.error}</Notice>
    </Card>
  )
}

/** One image suggestion: the candidates, with the optional source folder. */
function ImageDetail({ id }) {
  const poll = usePolling(() => get('/api/image-suggestions/' + id), 3000)
  const [folder, setFolder] = useState(null)
  const saver = useAction()
  const item = poll.data ? poll.data.suggestion : null

  if (!item) return poll.error ? <LoadError error={poll.error} /> : <Loading />

  const typed = folder === null ? item.folder : folder
  const save = () =>
    saver.run(async () => {
      await post('/api/image-suggestions/' + item.id + '/folder', { folder: typed })
      poll.reload()
      return ''
    })
  const view = imageOutcome(item)
  const job = item.job

  return (
    <>
      <p style={{ marginBottom: 12 }}><a href="#/fixes">← All source fixes</a></p>
      <Card title={item.container} sub={item.wrong} actions={<Lamp tone={view.tone}>{view.word}</Lamp>}>
        <p>{item.reason}</p>
        <p className="small muted" style={{ marginTop: 8 }}>
          Container now: {item.container_status || item.state}. Sentinel changes nothing until you choose one image below.
          A passed test shows that the image starts, not that your app works with it.
        </p>
      </Card>

      {job ? <Notice kind={job.state === 'failed' ? 'error' : job.state === 'done' ? 'ok' : 'info'}>{job.message}</Notice> : null}

      <Card title="Your source (optional)" sub="The folder with the compose file or Dockerfile that names the image. Without it, only the container is replaced.">
        <Field label="Folder">
          <input className="input mono" value={typed} placeholder="/home/you/project" spellCheck={false} onChange={(event) => setFolder(event.target.value)} />
        </Field>
        <div style={{ marginTop: 10 }}>
          <ActionButton working={saver.working} disabled={typed.trim() === ''} onClick={save}>Show source</ActionButton>
        </div>
        <Notice kind="error">{saver.error}</Notice>
      </Card>

      {item.candidates.map((candidate) => <Candidate key={candidate.image} item={item} candidate={candidate} reload={poll.reload} />)}
    </>
  )
}

/** Every image suggestion. */
function ImageList() {
  const poll = usePolling(() => get('/api/image-suggestions'), LIVE_MS)
  if (!poll.data || poll.data.suggestions.length === 0) return null

  return poll.data.suggestions.map((item) => {
    const view = imageOutcome(item)
    return (
      <Card key={'image-' + item.id} title={<a href={'#/fixes/image-' + item.id}>{item.container}</a>} sub={item.wrong} actions={<Lamp tone={view.tone}>{view.word}</Lamp>}>
        <p className="small">
          {item.candidates.map((candidate) => candidate.image).join(' or ')}
          {item.candidates.length > 0 && item.candidates[0].name_note ? ' (nearest match, not the actual match)' : ''}
        </p>
      </Card>
    )
  })
}

/** Every correction, and the image suggestions above them. */
function List() {
  const poll = usePolling(() => get('/api/corrections'), LIVE_MS)
  const images = usePolling(() => get('/api/image-suggestions'), LIVE_MS)
  if (!poll.data) return poll.error ? <LoadError error={poll.error} /> : <Loading />

  const items = poll.data.corrections
  const empty = items.length === 0 && !(images.data && images.data.suggestions.length > 0)
  if (empty) return <Empty>Nothing to fix. When Sentinel corrects a start command or finds a nearby image for a name that cannot be pulled, it appears here.</Empty>

  return (
    <>
      <ImageList />
      {items.map((item) => {
        const view = outcome(item)
        return (
          <Card key={item.id} title={<a href={'#/fixes/' + item.id}>{item.container}</a>} sub={item.image} actions={<Lamp tone={view.tone}>{view.word}</Lamp>}>
            <Commands item={item} />
          </Card>
        )
      })}
    </>
  )
}

/** The source fixes page. */
export default function Fixes({ param }) {
  return (
    <div className="page">
      <h1 className="page-title" style={{ fontSize: 34, lineHeight: 1.15 }}>Source fixes</h1>
      <p className="page-lead" style={{ marginBottom: 20 }}>Sentinel fixes the container. Fix your source here so the next build stays fixed. Image names that do not exist are listed with the nearest real images.</p>
      {param === '' ? <SourceCheck /> : null}
      {/^image-\d+$/.test(param) ? <ImageDetail id={param.slice(6)} /> : /^\d+$/.test(param) ? <Detail id={param} /> : <List />}
    </div>
  )
}

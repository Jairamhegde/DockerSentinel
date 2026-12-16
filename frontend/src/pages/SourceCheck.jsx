// Source check: looks at the image names in your Dockerfile and compose file before you build. For a name that
// does not exist it shows the nearest real images (scores, sandbox test) and changes the line when you choose.

import { useState } from 'react'
import { get, post } from '../api.js'
import { ActionButton, Card, Field, Lamp, Notice } from '../components.jsx'
import { useAction, usePolling } from '../hooks.js'

/** What the sandbox test of one candidate showed. It proves the image starts, not that the app works. */
export function TestResult({ test }) {
  if (!test) return null
  return (
    <p className="small" style={{ marginTop: 8 }}>
      <Lamp tone={test.passed ? 'run' : 'fail'}>{test.passed ? 'Started in a test' : 'Did not pass the test'}</Lamp>{' '}
      {test.reason}. Tested {test.network ? 'with' : 'without'} network.
    </p>
  )
}

/** Where an image name is written: "Dockerfile line 1", or the compose service when it comes from a variable. */
function places(item) {
  return item.where
    .map((place) => (place.editable === false ? "compose service '" + place.service + "' (from a variable)" : place.file + ' line ' + place.line))
    .join(', ')
}

/** One suggested image for a missing name, with the button that changes the line. */
function Candidate({ checkId, item, candidate, onChanged }) {
  const action = useAction()
  const changed = item.changed_to
  const editable = item.where.some((place) => place.editable !== false)

  const use = () => {
    if (!window.confirm('Change ' + item.image + ' to ' + candidate.image + ' in ' + places(item) + '?\n\nA backup of each file is kept. Nothing is built.')) return
    action.run(async () => {
      await post('/api/source-check/' + checkId + '/choose', { image: item.image, to: candidate.image, confirm: true })
      onChanged()
      return ''
    })
  }

  return (
    <Card
      title={candidate.image}
      sub={'Name match ' + candidate.name_score + '% · ' + (candidate.official ? 'official Docker image' : candidate.stars + ' stars')}
      actions={changed === candidate.image ? <Lamp tone="run">Chosen</Lamp> : null}
    >
      {candidate.description ? <p className="small muted">{candidate.description}</p> : null}
      {candidate.name_note ? <Notice kind="info">{candidate.name_note}</Notice> : null}
      {candidate.tag_changed ? <p className="small" style={{ marginTop: 8 }}>The tag was changed too (tag match {candidate.tag_score}%).</p> : null}
      {candidate.tag_note ? <Notice kind="info">{candidate.tag_note}</Notice> : null}
      {candidate.major_change ? <Notice kind="info">This is a different major version. Check that your app supports it.</Notice> : null}
      <TestResult test={candidate.test} />
      {!changed && !editable ? <Notice kind="info">This name comes from a variable or an override. Set it to {candidate.image} in your .env or compose file.</Notice> : null}
      {!changed && editable ? (
        <div style={{ marginTop: 12 }}>
          <ActionButton kind="primary" working={action.working} onClick={use}>Change {item.image} to this</ActionButton>
        </div>
      ) : null}
      <Notice kind="error">{action.error}</Notice>
    </Card>
  )
}

/** The words for an image that was not checked or does not need a change. */
const STATUS_WORDS = {
  local: 'On this machine',
  ok: 'Exists',
  unknown: 'Could not be checked',
}

/** One image name of the project and what the check found about it. */
function ImageResult({ checkId, item, onChanged }) {
  if (item.status !== 'missing') {
    return (
      <Card title={item.image} sub={places(item)} actions={<Lamp tone={item.status === 'unknown' ? 'idle' : 'run'}>{STATUS_WORDS[item.status]}</Lamp>}>
        {item.status === 'unknown' ? <p className="small muted">The registry could not be asked (no network?). Check again later.</p> : null}
      </Card>
    )
  }

  const reason = {
    offline: 'Docker Hub could not be reached, so nothing could be compared.',
    other_registry: 'This image is on another registry, which Sentinel cannot search. Check the name and your login.',
  }[item.search] || 'No image on Docker Hub is close to that name. Use another image.'

  return (
    <>
      <Card title={item.image} sub={places(item)} actions={<Lamp tone="fail">Does not exist</Lamp>}>
        {item.candidates.length > 0 ? <p className="small muted">The nearest real images are below. Choose one to change the line; nothing is built.</p> : <p>{reason}</p>}
      </Card>
      {item.candidates.map((candidate) => <Candidate key={candidate.image} checkId={checkId} item={item} candidate={candidate} onChanged={onChanged} />)}
    </>
  )
}

/** The source check: a folder, a button and the result. */
export default function SourceCheck() {
  const [folder, setFolder] = useState('')
  const [checkId, setCheckId] = useState(null)
  const starter = useAction()
  const poll = usePolling(() => (checkId ? get('/api/source-check/' + checkId) : Promise.resolve(null)), checkId ? 1500 : 0, [checkId])
  const check = poll.data ? poll.data.check : null

  const start = () =>
    starter.run(async () => {
      const answer = await post('/api/source-check', { folder })
      setCheckId(answer.check.id)
      return ''
    })

  const running = check && check.state === 'running'
  const missing = check && check.state === 'done' ? check.results.filter((item) => item.status === 'missing') : []

  return (
    <>
      <Card
        title="Check my image names"
        sub="Reads the FROM and image: lines of your Dockerfile and compose file before you build. The registry is asked; nothing is downloaded until a similar image is found, and then it is tested in a sandbox."
      >
        <Field label="Project folder">
          <input className="input mono" value={folder} placeholder="/home/you/project" spellCheck={false} onChange={(event) => setFolder(event.target.value)} />
        </Field>
        <div style={{ marginTop: 10 }}>
          <ActionButton kind="primary" working={starter.working} disabled={folder.trim() === '' || running} onClick={start}>Check</ActionButton>
        </div>
        <Notice kind="error">{starter.error}</Notice>
        {running ? <Notice kind="info">{check.message || 'Checking'}…</Notice> : null}
        {check && check.state === 'failed' ? <Notice kind="error">{check.message}</Notice> : null}
        {check && check.state === 'done' ? (check.notes || []).map((note) => <Notice key={note} kind="info">{note}</Notice>) : null}
        {check && check.state === 'done' && check.found === 0 ? <Notice kind="info">No image names to check (only FROM and image: lines are read).</Notice> : null}
        {check && check.state === 'done' && check.found > 0 && missing.length === 0 ? <Notice kind="ok">Every image name that could be checked exists.</Notice> : null}
        {check && check.state === 'done' && missing.length > 0 ? <Notice kind="info">{missing.length} image name(s) do not exist. After you change a line, build again.</Notice> : null}
      </Card>

      {check && check.state === 'done'
        ? check.results.map((item) => <ImageResult key={item.image} checkId={check.id} item={item} onChanged={poll.reload} />)
        : null}
    </>
  )
}

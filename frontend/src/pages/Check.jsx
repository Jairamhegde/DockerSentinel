// Pre-deploy check: test a new image next to the running container, then (only if it passes) replace the container.

import { useEffect, useRef, useState } from 'react'
import { get, post } from '../api.js'
import { ActionButton, Card, CopyLine, Field, Notice } from '../components.jsx'
import { checkCommand, sentence } from '../format.js'
import { useAction, usePolling } from '../hooks.js'

// Remembered while the page is left and opened again, so a running check is not lost.
// The id is also put in the address (#/check/<id>), so a reload or a shared link shows the same check.
let rememberedCheckId = null

/** The look of a check: the word, the colour family, and the width of the progress bar. */
function describe(check) {
  if (!check) return { word: 'Not run yet', tone: 'idle', width: 0 }
  const share = check.wait > 0 ? Math.min(100, (check.elapsed / check.wait) * 100) : 0
  if (check.state === 'running') return { word: 'Running', tone: 'fix', width: share }
  if (check.state === 'passed') return { word: 'Passed', tone: 'run', width: 100 }
  if (check.state === 'failed') return { word: 'Failed', tone: 'fail', width: Math.max(4, share) }
  return { word: 'Could not run', tone: 'fail', width: 0 }
}

/** The pre-deploy check page. */
export default function Check({ param }) {
  const [image, setImage] = useState('')
  const [container, setContainer] = useState('')
  const [oneShot, setOneShot] = useState(false)
  const [checkId, setCheckId] = useState(param || rememberedCheckId)
  const [pollMs, setPollMs] = useState(param || rememberedCheckId ? 1000 : 0)
  const containers = usePolling(() => get('/api/containers'), 15000)
  const starter = useAction()
  const replacer = useAction()

  const poll = usePolling(
    () => (checkId ? get('/api/checks/' + checkId) : Promise.resolve(null)),
    pollMs,
    [checkId],
  )
  const check = poll.data ? poll.data.check : null

  // When a check is opened from an address, fill the form with what it tested.
  const filledFor = useRef(null)
  useEffect(() => {
    if (check && filledFor.current !== check.id) {
      filledFor.current = check.id
      setImage(check.image)
      setContainer(check.container || '')
    }
  }, [check])

  // An address like #/check/ab12cd34 selects that check.
  useEffect(() => {
    if (param && /^[0-9a-f]+$/.test(param) && param !== checkId) {
      rememberedCheckId = param
      setCheckId(param)
      setPollMs(1000)
    }
  }, [param, checkId])

  // Ask for the state every second while the check runs, and stop once it has ended.
  useEffect(() => {
    if (check && check.state !== 'running') setPollMs(0)
  }, [check])
  const view = describe(check)
  const finished = check !== null && check.state !== 'running'
  const busy = check !== null && check.state === 'running'

  const choices = (containers.data ? containers.data.containers : []).filter((item) => !item.archived)

  const run = () =>
    starter.run(async () => {
      replacer.clear()
      const body = { image: image.trim(), one_shot: oneShot }
      if (container) body.container = container
      const result = await post('/api/checks', body)
      rememberedCheckId = result.check.id
      setCheckId(result.check.id)
      setPollMs(1000)
      window.location.hash = '#/check/' + result.check.id
      return ''
    })

  const replace = () => {
    const text = 'Replace ' + check.container + ' with ' + check.image + '?\n\nThe running container is stopped and kept as a "previous" copy so you can roll back.'
    if (!window.confirm(text)) return
    replacer.run(async () => {
      const result = await post('/api/checks/' + check.id + '/replace', { confirm: true })
      poll.reload()
      return result.message
    })
  }

  // The text in the Result card.
  let reason = 'Enter an image and run the check.'
  let detail = ''
  if (check) {
    reason = check.state === 'running' ? 'Testing ' + check.image + '…' : sentence(check.reason) + (check.reason.endsWith('.') ? '' : '.')
    if (check.state === 'passed') detail = 'This confirms the image starts and stays up. It does not prove the app works with your real data.'
    if (check.state === 'failed' && check.findings.length > 0) detail = 'Why it failed and how to fix it is below.'
    if (check.state === 'error') detail = 'This is not a verdict about the image. Fix the problem above and run the check again.'
  }

  // The text in the "next step" band.
  let nextTitle = 'Run a check to see the result'
  let nextNote = 'The check never changes your running containers.'
  if (check && check.state === 'running') { nextTitle = 'Check in progress'; nextNote = 'The test copy is removed when it ends.' }
  if (check && check.state === 'passed') {
    if (check.replaced) {
      nextTitle = check.container + ' now runs ' + check.image
      nextNote = check.replaced.message
    } else if (check.container) {
      nextTitle = 'Ready to deploy'
      nextNote = check.can_replace
        ? 'Replacing keeps the previous container (stopped) so you can always roll back. If the replacement fails, the previous one is restored.'
        : 'Replacing needs Ansible, which was not found on this computer. You can still deploy the image yourself.'
    } else {
      nextTitle = 'Image passed'
      nextNote = 'Choose a running container above to test with its settings and to be able to replace it.'
    }
  }
  if (check && (check.state === 'failed' || check.state === 'error')) {
    nextTitle = 'No changes made'
    nextNote = check.container ? 'Your running ' + check.container + ' container was not touched. Fix the image, then run the check again.' : 'Nothing was changed. Fix the image, then run the check again.'
  }

  return (
    <div className="page">
      <div className="page-head" style={{ alignItems: 'flex-end' }}>
        <div>
          <h1 className="page-title" style={{ fontSize: 34, lineHeight: 1.15 }}>Pre-deploy check</h1>
          <p className="page-lead">A new image is tested in a separate container while the current one keeps running. It is deployed only if the test passes.</p>
        </div>
      </div>

      <div className="three" style={{ marginTop: 20 }}>
        <section className="card" aria-label="New image" style={{ marginBottom: 0 }}>
          <div className="label">1. New image</div>
          <div className="stack" style={{ marginTop: 10, gap: 12 }}>
            <Field label="Image">
              <input className="input mono" value={image} placeholder="myapp:2" onChange={(event) => setImage(event.target.value)} disabled={busy} spellCheck={false} />
            </Field>
            <Field label="Container it will replace">
              <select className="input" value={container} onChange={(event) => setContainer(event.target.value)} disabled={busy}>
                <option value="">None, image only</option>
                {choices.map((item) => <option key={item.id} value={item.name}>{item.name}</option>)}
              </select>
            </Field>
            <label className="check">
              <input type="checkbox" checked={oneShot} onChange={(event) => setOneShot(event.target.checked)} disabled={busy} />
              <span className="small">A job that finishes by itself</span>
            </label>
            <ActionButton kind="primary" working={starter.working} disabled={busy || image.trim() === ''} onClick={run}>Run check</ActionButton>
          </div>
          <Notice kind="error">{starter.error}</Notice>
        </section>

        <section className="card" aria-label="Test run" style={{ marginBottom: 0 }}>
          <div className="label">2. Test run</div>
          <div style={{ fontWeight: 700, fontSize: 17, marginTop: 4 }}>A temporary container runs for {check ? Math.round(check.wait) : 30} seconds</div>
          <div className="meter" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(view.width)} aria-label="Test progress">
            <div style={{ width: view.width + '%', background: view.tone === 'run' ? 'var(--run)' : view.tone === 'fail' ? 'var(--fail)' : 'var(--ink)' }} />
          </div>
          <div className="row mono small muted" style={{ justifyContent: 'space-between', gap: 8 }}>
            <span>0 s</span>
            <span>{check ? (check.state === 'running' ? Math.floor(check.elapsed) + ' s' : check.state === 'passed' ? 'still running' : 'stopped at ' + Math.round(check.elapsed) + ' s') : ''}</span>
            <span>{check ? Math.round(check.wait) : 30} s</span>
          </div>
          <ul style={{ margin: '16px 0 0', padding: '0 0 0 18px', fontSize: 14, lineHeight: 1.7, color: 'var(--ink-2)' }}>
            <li>No ports or volumes attached</li>
            <li>{container ? 'Environment variables copied from ' + container : 'Image defaults only'}</li>
            <li>Removed after the test</li>
          </ul>
        </section>

        <section className="card" aria-label="Result" aria-live="polite" style={{ marginBottom: 0 }}>
          <div className="label">3. Result</div>
          <div className={'verdict ' + view.tone}>
            <span className={'ink-' + view.tone} style={view.tone === 'idle' ? { color: 'var(--muted)' } : undefined}>{view.word}</span>
          </div>
          <p style={{ fontWeight: 600, lineHeight: 1.5 }}>{reason}</p>
          {detail ? <p style={{ margin: '8px 0 0', fontSize: 14, lineHeight: 1.5, color: 'var(--ink-2)' }}>{detail}</p> : null}
        </section>
      </div>

      {check && check.state === 'failed' && check.findings.length > 0 ? (
        <div style={{ marginTop: 16 }}>
          <Card title="Why it failed and how to fix it">
            {check.findings.map((item, index) => (
              <div key={index} style={{ marginTop: index ? 18 : 0 }}>
                <p style={{ fontWeight: 600, lineHeight: 1.5 }}>{item.cause}</p>
                {item.fix ? <p style={{ margin: '6px 0 0', color: 'var(--ink-2)', lineHeight: 1.55 }}>{item.fix}</p> : null}
                {item.command ? <div style={{ marginTop: 10 }}><CopyLine text={item.command} /></div> : null}
              </div>
            ))}
          </Card>
        </div>
      ) : null}

      <section className="card" aria-label="Next step" style={{ marginTop: 16 }}>
        <div className="row" style={{ justifyContent: 'space-between', gap: 16 }}>
          <div style={{ flex: '1 1 420px', minWidth: 0 }}>
            <div style={{ fontWeight: 700, fontSize: 17 }}>{nextTitle}</div>
            <div style={{ fontSize: 14, color: 'var(--ink-2)', marginTop: 4, lineHeight: 1.5, wordBreak: 'break-word' }}>{nextNote}</div>
          </div>
          {finished && check.state === 'passed' && check.container && !check.replaced && check.can_replace ? (
            <ActionButton kind="primary" working={replacer.working} onClick={replace}>Replace {check.container}</ActionButton>
          ) : null}
        </div>
        <Notice kind="error">{replacer.error}</Notice>
        <Notice kind="ok">{replacer.message}</Notice>
      </section>

      <section aria-label="Command line" className="row" style={{ marginTop: 22, alignItems: 'flex-start', gap: '18px 32px' }}>
        <div style={{ flex: '1 1 520px', minWidth: 0 }}>
          <div className="label" style={{ marginBottom: 6 }}>Command line</div>
          <pre className="mono" style={{ background: 'var(--white)', border: '1px solid var(--line)', borderRadius: 6, padding: '12px 16px', fontSize: 14, wordBreak: 'break-all' }}>
            {checkCommand(image.trim(), container, true, oneShot)}
          </pre>
        </div>
        <div style={{ flex: '0 0 220px' }}>
          <div className="label" style={{ marginBottom: 6 }}>Exit codes</div>
          <ul style={{ listStyle: 'none', margin: 0, padding: 0, fontSize: 14, lineHeight: 1.7 }}>
            <li><code>0</code> passed</li>
            <li><code>1</code> failed the test</li>
            <li><code>2</code> could not run the test</li>
          </ul>
        </div>
      </section>
    </div>
  )
}

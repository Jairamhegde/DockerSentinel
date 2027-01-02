// Dropdown to inspect previously recorded good image versions and roll back safely to any chosen one.

import { useEffect, useState } from 'react'
import { get, post } from './api.js'
import { LoadError, Loading, Notice } from './components.jsx'
import { formatTime, shortId } from './format.js'
import { usePolling } from './hooks.js'
import { machineUrl } from './machines.js'

function optionLabel(item) {
  const parts = [formatTime(item.taken_at).slice(0, 16), shortId(item.image_id)]
  if (item.command) parts.push(item.command.slice(0, 32))
  if (item.runs > 1) parts.push(item.runs + ' runs')
  if (item.match != null) parts.push(item.match + '% match')
  if (item.current) parts.push('current')
  else if (!item.available) parts.push('image removed')
  return parts.join(' · ')
}

export default function VersionRollback({ container, containerId = '', machine = 'local', machineName = 'This computer', engine = '', onDone }) {
  const path = machineUrl('/api/containers/' + encodeURIComponent(container) + '/versions', machine)
  const versions = usePolling(() => get(path), 0, [container, machine])
  const [selected, setSelected] = useState('')
  const [testFirst, setTestFirst] = useState(true)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState(null)

  const data = versions.data
  const items = data ? data.versions : []

  useEffect(() => {
    if (!data) return
    const currentValid = items.some((item) => item.image_id === selected && !item.current && item.available)
    if (!currentValid) {
      const firstRollback = items.find((item) => !item.current && item.available)
      setSelected(firstRollback ? firstRollback.image_id : '')
    }
  }, [data])

  const picked = items.find((item) => item.image_id === selected) || null
  const blocked = !data || !data.can_rollback || !picked || busy || picked.current || !picked.available

  async function rollback() {
    if (blocked) return
    const target = shortId(picked.image_id)
    const msg =
      `Roll back "${container}" on "${machineName}" to ${target} (${formatTime(picked.taken_at).slice(0, 16)})?\n\n` +
      `• The current container will be kept quarantined as "${container}-previous-...".\n` +
      `• Databases and mounted volumes are NOT rolled back.`
    if (!window.confirm(msg)) return

    setBusy(true)
    setFeedback(null)
    try {
      const response = await post('/api/containers/' + encodeURIComponent(container) + '/rollback', {
        machine,
        name: machineName,
        engine,
        id: data.container_id || containerId,
        image_id: picked.image_id,
        test_first: testFirst,
        confirm: true,
      })
      setFeedback({ kind: 'info', text: response.message })
      await versions.reload()
      if (onDone) await onDone()
    } catch (error) {
      setFeedback({ kind: 'error', text: error.message })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div style={{ marginTop: 16 }}>
      <div className="detail-report-head">
        <h3>Rollback to a previous good version</h3>
        <button type="button" className="btn soft" onClick={versions.reload} disabled={busy}>Refresh versions</button>
      </div>
      <LoadError error={versions.error} />
      {!data && !versions.error ? <Loading /> : null}
      {data ? (
        <div style={{ display: 'grid', gap: 10, marginTop: 8 }}>
          {items.length === 0 ? (
            <p className="muted small">No good versions recorded yet. A version is saved after running stably (30 s by default). Up to {data.keep_limit} distinct good images are kept per app.</p>
          ) : (
            <>
              <label style={{ display: 'grid', gap: 6 }}>
                <span className="small muted">Choose a recorded good version (keeps up to {data.keep_limit} distinct images on disk)</span>
                <select className="input mono" value={selected} onChange={(event) => setSelected(event.target.value)} disabled={busy}>
                  <option value="">Select a version…</option>
                  {items.map((item) => (
                    <option key={item.image_id} value={item.image_id} disabled={item.current || !item.available}>
                      {optionLabel(item)}
                    </option>
                  ))}
                </select>
              </label>

              {picked ? (
                <div className="small" style={{ border: '1px solid var(--line)', borderRadius: 8, padding: '10px 12px', display: 'grid', gap: 4 }}>
                  <div><strong>Image ID:</strong> <span className="mono">{shortId(picked.image_id)}</span>{picked.image ? <> ({picked.image})</> : null}</div>
                  <div><strong>Last worked:</strong> {formatTime(picked.taken_at)} · <strong>Good runs:</strong> {picked.runs}</div>
                  {picked.command ? <div><strong>Command:</strong> <span className="mono">{picked.command}</span></div> : null}
                  {picked.changes && picked.changes.length > 0 ? (
                    <div>
                      <strong>Differences vs. current ({picked.change_count}):</strong>
                      <ul style={{ margin: '4px 0 0 18px' }}>
                        {picked.changes.map((line, index) => <li key={index}>{line}</li>)}
                      </ul>
                    </div>
                  ) : null}
                </div>
              ) : null}

              {data.compose ? <Notice kind="warning">This container is managed by Docker Compose. Change the image in your compose file and run <code>docker compose up -d</code> instead.</Notice> : null}
              {!data.ansible ? <Notice kind="warning">Ansible is not installed on this computer, so rollback is disabled.</Notice> : null}
              {!data.compose && data.ansible && !data.can_rollback ? <Notice kind="warning">Switch off monitor-only mode (and do not use <code>--no-recover</code>) to roll back on this machine.</Notice> : null}

              <label className="row small" style={{ gap: 8 }}>
                <input type="checkbox" checked={testFirst} onChange={(event) => setTestFirst(event.target.checked)} disabled={busy} />
                Test this version in a throwaway copy first (no ports, no volumes)
              </label>

              <div>
                <button type="button" className="btn primary" disabled={blocked} onClick={rollback}>
                  {busy ? (testFirst ? 'Testing & rolling back…' : 'Rolling back…') : 'Roll back to selected version'}
                </button>
              </div>
              <p className="muted small">Only the container image is rolled back; databases and mounted volumes are not reverted. The current container is kept quarantined so you can go back.</p>
            </>
          )}
        </div>
      ) : null}
      {feedback ? <div style={{ marginTop: 10 }}><Notice kind={feedback.kind}>{feedback.text}</Notice></div> : null}
    </div>
  )
}

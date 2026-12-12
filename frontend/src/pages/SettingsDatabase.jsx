// Settings section: the database. Health, backup, and the two ways to remove data.

import { useState } from 'react'
import { get, post } from '../api.js'
import { ActionButton, Field, Loading, LoadError, Notice } from '../components.jsx'
import { formatBytes } from '../format.js'
import { useAction, usePolling } from '../hooks.js'

/** Backup button: saves a copy next to the database and says where. */
function Backup({ onDone }) {
  const action = useAction()
  const run = () =>
    action.run(async () => {
      const result = await post('/api/db/backup')
      onDone()
      return 'Backup saved to ' + result.path
    })
  return (
    <div>
      <ActionButton working={action.working} onClick={run}>Back up now</ActionButton>
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
    </div>
  )
}

/** Delete problems, snapshots and activity older than N days. */
function Prune({ onDone }) {
  const [days, setDays] = useState('30')
  const action = useAction()
  const run = () => {
    const number = Number(days)
    if (!Number.isInteger(number) || number < 1) {
      return action.run(async () => { throw new Error('Enter a whole number of days (1 or more).') })
    }
    if (!window.confirm('Delete everything older than ' + number + ' days? The newest good version of each app is kept.')) return
    action.run(async () => {
      const result = await post('/api/db/prune', { days: number })
      onDone()
      return 'Removed ' + result.removed.diagnoses + ' report(s) and ' + result.removed.snapshots + ' snapshot(s).'
    })
  }
  return (
    <div>
      <div className="row" style={{ alignItems: 'flex-end' }}>
        <Field label="Delete data older than (days)">
          <input className="input" type="number" min="1" value={days} onChange={(event) => setDays(event.target.value)} style={{ width: 160 }} />
        </Field>
        <ActionButton working={action.working} onClick={run}>Delete old data</ActionButton>
      </div>
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
    </div>
  )
}

/** Permanently clear chosen data. The user must type DELETE; a backup is saved first. */
function Truncate({ onDone }) {
  const [tickets, setTickets] = useState(false)
  const [snapshots, setSnapshots] = useState(false)
  const [accounts, setAccounts] = useState(false)
  const [word, setWord] = useState('')
  const action = useAction()

  const run = () =>
    action.run(async () => {
      const result = await post('/api/db/truncate', { tickets, snapshots, accounts, confirm: word })
      setWord('')
      setTickets(false)
      setSnapshots(false)
      setAccounts(false)
      onDone()
      const total = Object.values(result.removed).reduce((sum, count) => sum + count, 0)
      return 'Deleted ' + total + ' row(s). A backup was saved first: ' + result.backup
    })

  return (
    <div>
      <Notice kind="error">This cannot be undone. A backup is saved first, so you can restore it by hand.</Notice>
      <label className="check"><input type="checkbox" checked={tickets} onChange={(event) => setTickets(event.target.checked)} /><span>Reports, recovery history and the event log</span></label>
      <label className="check"><input type="checkbox" checked={snapshots} onChange={(event) => setSnapshots(event.target.checked)} /><span>Run history (including the last good versions used for rollback)</span></label>
      <label className="check"><input type="checkbox" checked={accounts} onChange={(event) => setAccounts(event.target.checked)} /><span>Telegram users, web sign-ups and bot state</span></label>
      <div className="row" style={{ marginTop: 10, alignItems: 'flex-end' }}>
        <Field label="Type DELETE to confirm">
          <input className="input" type="text" value={word} onChange={(event) => setWord(event.target.value)} style={{ width: 180 }} autoComplete="off" />
        </Field>
        <ActionButton working={action.working} kind="danger" onClick={run} disabled={!(tickets || snapshots || accounts) || word !== 'DELETE'}>
          Delete permanently
        </ActionButton>
      </div>
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
    </div>
  )
}

/** The database card. */
export default function SettingsDatabase() {
  const info = usePolling(() => get('/api/db'), 0)

  return (
    <div id="database">
      <div className="card-head">
        <p className="card-sub" style={{ margin: 0 }}>Everything is kept until you remove it here.</p>
        <button type="button" className="btn small" onClick={info.reload}>Refresh</button>
      </div>
      <LoadError error={info.error} />
      {!info.data && !info.error ? <Loading /> : null}
      {info.data ? (
        <div className="facts">
          <div><div className="label">File</div><div className="value mono" style={{ fontSize: 13, fontWeight: 500 }}>{info.data.path}</div></div>
          <div><div className="label">Size</div><div className="value">{formatBytes(info.data.size)}</div></div>
          <div><div className="label">Schema version</div><div className="value">{info.data.version}</div></div>
          <div><div className="label">Integrity</div><div className="value">{info.data.integrity}</div></div>
          {Object.entries(info.data.rows).map(([table, count]) => (
            <div key={table}><div className="label">{table}</div><div className="value">{count}</div></div>
          ))}
        </div>
      ) : null}
      <div className="stack" style={{ marginTop: 20, gap: 22 }}>
        <div><div className="label" style={{ marginBottom: 8 }}>Backup</div><Backup onDone={info.reload} /></div>
        <div><div className="label" style={{ marginBottom: 8 }}>Delete old data</div><Prune onDone={info.reload} /></div>
        <div><div className="label" style={{ marginBottom: 8 }}>Delete data permanently</div><Truncate onDone={info.reload} /></div>
      </div>
    </div>
  )
}

// Database: health, backup, and the two ways to remove data (older than N days, or everything chosen).

import { useState } from 'react'
import { get, post } from '../api.js'
import { ActionButton, Field, Loading, LoadError, Notice, Section } from '../components.jsx'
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
    <>
      <ActionButton working={action.working} onClick={run}>Back up now</ActionButton>
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
    </>
  )
}

/** Delete tickets, snapshots and activity older than N days. */
function Prune({ onDone }) {
  const [days, setDays] = useState('30')
  const action = useAction()
  const run = () => {
    const number = Number(days)
    if (!Number.isInteger(number) || number < 1) return action.run(async () => { throw new Error('Enter a whole number of days (1 or more).') })
    if (!window.confirm('Delete everything older than ' + number + ' days? The newest good version of each app is kept.')) return
    action.run(async () => {
      const result = await post('/api/db/prune', { days: number })
      onDone()
      return 'Removed ' + result.removed.diagnoses + ' ticket(s) and ' + result.removed.snapshots + ' snapshot(s).'
    })
  }
  return (
    <>
      <div className="row">
        <Field label="Delete data older than (days)">
          <input type="number" min="1" value={days} onChange={(event) => setDays(event.target.value)} style={{ width: 120 }} />
        </Field>
        <ActionButton working={action.working} onClick={run}>Delete old data</ActionButton>
      </div>
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
    </>
  )
}

/** Permanently clear chosen data. The user must type DELETE; a backup is saved first. */
function Truncate({ onDone }) {
  const [tickets, setTickets] = useState(false)
  const [snapshots, setSnapshots] = useState(false)
  const [accounts, setAccounts] = useState(false)
  const [word, setWord] = useState('')
  const action = useAction()

  const chosen = tickets || snapshots || accounts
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
    <>
      <div className="notice error" role="note">This cannot be undone (a backup is saved first, so you can restore it by hand).</div>
      <label className="row">
        <input type="checkbox" checked={tickets} onChange={(event) => setTickets(event.target.checked)} />
        Problems, recovery history and the activity log
      </label>
      <label className="row">
        <input type="checkbox" checked={snapshots} onChange={(event) => setSnapshots(event.target.checked)} />
        Run history (including the "last good" versions used for rollback)
      </label>
      <label className="row">
        <input type="checkbox" checked={accounts} onChange={(event) => setAccounts(event.target.checked)} />
        Telegram users, web sign-ups and bot state
      </label>
      <div className="row" style={{ marginTop: 10 }}>
        <Field label="Type DELETE to confirm">
          <input type="text" value={word} onChange={(event) => setWord(event.target.value)} style={{ width: 160 }} autoComplete="off" />
        </Field>
        <ActionButton working={action.working} kind="danger" onClick={run} disabled={!chosen || word !== 'DELETE'}>
          Delete permanently
        </ActionButton>
      </div>
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
    </>
  )
}

/** The database page. */
export default function Database() {
  const info = usePolling(() => get('/api/db'), 0)

  return (
    <>
      <Section title="Health" actions={<button className="button" onClick={info.reload}>Refresh</button>}>
        <LoadError error={info.error} />
        {!info.data && !info.error ? <Loading /> : null}
        {info.data ? (
          <div className="grid">
            <div className="fact"><div className="name">File</div><div className="value">{info.data.path}</div></div>
            <div className="fact"><div className="name">Size</div><div className="value">{formatBytes(info.data.size)}</div></div>
            <div className="fact"><div className="name">Schema version</div><div className="value">{info.data.version}</div></div>
            <div className="fact"><div className="name">Integrity</div><div className="value">{info.data.integrity}</div></div>
            <div className="fact"><div className="name">Journal</div><div className="value">{info.data.journal_mode}</div></div>
            {Object.entries(info.data.rows).map(([table, count]) => (
              <div className="fact" key={table}><div className="name">{table}</div><div className="value">{count}</div></div>
            ))}
          </div>
        ) : null}
        <p className="muted">Nothing is deleted automatically unless you set a retention period in Settings.</p>
      </Section>
      <Section title="Backup"><Backup onDone={info.reload} /></Section>
      <Section title="Delete old data"><Prune onDone={info.reload} /></Section>
      <Section title="Delete data permanently"><Truncate onDone={info.reload} /></Section>
    </>
  )
}

// People & alerts: who receives Telegram alerts, who signed up on the web page, and a test message.

import { useState } from 'react'
import { del, get, post } from '../api.js'
import { ActionButton, Badge, Empty, Field, Loading, LoadError, Notice, Section } from '../components.jsx'
import { formatTime } from '../format.js'
import { useAction, usePolling } from '../hooks.js'

/** The form that allows a new phone number to register with the Telegram bot. */
function AddUser({ onAdded }) {
  const [phone, setPhone] = useState('')
  const [name, setName] = useState('')
  const [admin, setAdmin] = useState(false)
  const action = useAction()

  const submit = (event) => {
    event.preventDefault()
    action.run(async () => {
      const result = await post('/api/users', { phone, name, admin })
      setPhone('')
      setName('')
      setAdmin(false)
      onAdded()
      return result.created ? 'Added ' + result.phone_masked + '.' : 'Updated ' + result.phone_masked + '.'
    })
  }

  return (
    <form onSubmit={submit}>
      <div className="form-grid">
        <Field label="Phone number" help="With country code, e.g. +91 98765 43210">
          <input type="tel" value={phone} onChange={(event) => setPhone(event.target.value)} required />
        </Field>
        <Field label="Name">
          <input type="text" value={name} maxLength={80} onChange={(event) => setName(event.target.value)} required />
        </Field>
      </div>
      <div className="row" style={{ marginTop: 10 }}>
        <label className="row">
          <input type="checkbox" checked={admin} onChange={(event) => setAdmin(event.target.checked)} />
          Also receives admin messages
        </label>
        <ActionButton working={action.working} kind="primary" onClick={submit}>Allow this number</ActionButton>
      </div>
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
    </form>
  )
}

/** The people page. */
export default function People() {
  const users = usePolling(() => get('/api/users'), 6000)
  const subscribers = usePolling(() => get('/api/subscribers'), 10000)
  const removal = useAction()
  const test = useAction()
  const [testResult, setTestResult] = useState(null)

  const remove = (user) => {
    if (!window.confirm('Remove ' + user.name + ' (' + user.phone_masked + ')? They will stop receiving alerts.')) return
    removal.run(async () => {
      await del('/api/users/' + encodeURIComponent(user.phone))
      users.reload()
      return 'Removed ' + user.name + '.'
    })
  }

  const sendTest = () =>
    test.run(async () => {
      const result = await post('/api/notify/test')
      setTestResult(result)
    })

  return (
    <>
      <Section title="Telegram users" actions={<ActionButton working={test.working} onClick={sendTest}>Send a test message</ActionButton>}>
        <p className="muted">
          Allow a phone number here, then that person opens your bot in Telegram, presses Start and shares their number.
          Unknown numbers get nothing.
        </p>
        <Notice kind="error">{test.error}</Notice>
        {testResult ? (
          <Notice kind={testResult.sent.length > 0 ? 'ok' : 'info'}>
            {testResult.message ||
              'Sent to: ' + (testResult.sent.join(', ') || 'nobody (no active users yet)') +
              (testResult.failed.length ? '. Failed: ' + testResult.failed.map((f) => f.name + ' (' + f.error + ')').join(', ') : '.')}
          </Notice>
        ) : null}
        <LoadError error={users.error} />
        <Notice kind="error">{removal.error}</Notice>
        <Notice kind="ok">{removal.message}</Notice>
        {!users.data && !users.error ? <Loading /> : null}
        {users.data && users.data.users.length === 0 ? <Empty>No users yet.</Empty> : null}
        {users.data && users.data.users.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Name</th><th>Phone</th><th>Role</th><th>Status</th><th>Muted until</th><th /></tr></thead>
              <tbody>
                {users.data.users.map((user) => (
                  <tr key={user.phone}>
                    <td>{user.name}</td>
                    <td className="muted">{user.phone_masked}</td>
                    <td>{user.role}</td>
                    <td><Badge word={user.status} /></td>
                    <td className="muted">{formatTime(user.muted_until)}</td>
                    <td><button className="button" onClick={() => remove(user)}>Remove</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        <h3 style={{ marginTop: 14 }}>Allow a new number</h3>
        <AddUser onAdded={users.reload} />
      </Section>

      <Section title="Web sign-ups">
        <p className="muted">People who entered their email on the sign-up page (<code>sentinel web</code>).</p>
        <LoadError error={subscribers.error} />
        {subscribers.data && subscribers.data.subscribers.length === 0 ? <Empty>Nobody has signed up.</Empty> : null}
        {subscribers.data && subscribers.data.subscribers.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Name</th><th>Email</th><th>Telegram linked</th><th>Active</th><th>Signed up</th></tr></thead>
              <tbody>
                {subscribers.data.subscribers.map((item) => (
                  <tr key={item.email}>
                    <td>{item.name}</td>
                    <td>{item.email}</td>
                    <td>{item.telegram ? 'yes' : 'no'}</td>
                    <td><Badge word={item.active ? 'active' : 'stopped'} text={item.active ? 'yes' : 'no'} /></td>
                    <td className="muted">{formatTime(item.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Section>
    </>
  )
}

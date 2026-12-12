// Settings: where alerts go. A person only says WHERE they want alerts (an email address, a phone number
// for Telegram, a webhook address). The sending side (the mail account, the Telegram bot) is set up once by
// whoever runs DockerSentinel, in the .env file, and never appears here.

import { useState } from 'react'
import { del, get, post, put } from '../api.js'
import { ActionButton, Card, Empty, Field, Lamp, Loading, LoadError, Notice } from '../components.jsx'
import { ALERT_KINDS, kindsFromSetting, personStatus, settingFromKinds } from '../format.js'
import { useAction, usePolling } from '../hooks.js'
import SettingsDatabase from './SettingsDatabase.jsx'

// The message DockerSentinel posts to a webhook (see notifications/webhook.py).
const EXAMPLE_PAYLOAD = `{
  "text": "DockerSentinel: demo-app failed to start ...",
  "source": "DockerSentinel",
  "kind": "failed",
  "title": "demo-app failed to start",
  "container": "demo-app",
  "lines": ["Cause: The image has no 'python' program ...", "Action 1/3: roll back ..."],
  "time": "2026-12-06T11:17:28+00:00"
}`

/** The result of a "Send test", shown under the row it belongs to. */
function TestResult({ result }) {
  if (!result) return null
  return <Notice kind={result.ok ? 'ok' : 'error'}>{result.message}</Notice>
}

/** One row of the "Send alerts to" card: a name and a lamp on the left, the controls on the right. */
function Target({ name, description, on, children }) {
  return (
    <div className="channel" style={{ gridTemplateColumns: '210px minmax(0, 1fr)' }}>
      <div>
        <div style={{ fontWeight: 700 }}>{name}</div>
        <div className="small muted" style={{ margin: '2px 0 6px' }}>{description}</div>
        <Lamp tone={on ? 'run' : 'idle'}>{on ? 'On' : 'Off'}</Lamp>
      </div>
      <div>{children}</div>
    </div>
  )
}

/** Run a "Send test" for one channel and keep the answer. `extra` adds fields such as the address. */
function useTester() {
  const action = useAction()
  const [results, setResults] = useState({})
  const send = (slot, channel, extra = {}) =>
    action.run(async () => {
      try {
        const answer = await post('/api/notify/test', { channel, ...extra })
        setResults((old) => ({ ...old, [slot]: { ok: answer.ok, message: answer.message } }))
      } catch (error) {
        setResults((old) => ({ ...old, [slot]: { ok: false, message: error.message } }))
      }
      return ''
    })
  return { working: action.working, results, send }
}

/** Email: the addresses that receive alerts. */
function EmailTarget({ senderReady, tester }) {
  const people = usePolling(() => get('/api/subscribers'), 10000)
  const [address, setAddress] = useState('')
  const add = useAction()
  const remove = useAction()

  const list = (people.data ? people.data.subscribers : []).filter((item) => item.active)

  const submit = (event) => {
    event.preventDefault()
    add.run(async () => {
      await post('/api/subscribers', { email: address })
      setAddress('')
      people.reload()
      return 'Added. Alerts will be sent to this address.'
    })
  }
  const drop = (email) =>
    remove.run(async () => {
      await del('/api/subscribers/' + encodeURIComponent(email))
      people.reload()
      return 'Removed ' + email + '.'
    })

  return (
    <Target name="Email" description="Each alert in your inbox." on={list.length > 0}>
      {!senderReady ? (
        <Notice kind="info">
          Email cannot be sent yet: the mailbox that sends alerts is not set up on this computer. Whoever runs
          DockerSentinel sets it once in the <code>.env</code> file (see <code>.env.example</code>). You can still add
          your address now.
        </Notice>
      ) : null}
      <form onSubmit={submit} className="row" style={{ alignItems: 'flex-end' }}>
        <div style={{ flex: '1 1 260px' }}>
          <Field label="Your email address">
            <input className="input" type="email" value={address} placeholder="you@example.com" onChange={(event) => setAddress(event.target.value)} required />
          </Field>
        </div>
        <ActionButton kind="primary" working={add.working} onClick={submit} disabled={address.trim() === ''}>Add</ActionButton>
      </form>
      <Notice kind="error">{add.error}</Notice>
      <Notice kind="ok">{add.message}</Notice>
      <LoadError error={people.error} />
      <Notice kind="error">{remove.error}</Notice>
      {list.map((item) => (
        <div key={item.email}>
          <div className="row" style={{ justifyContent: 'space-between', padding: '10px 0', borderTop: '1px solid var(--line-soft)', marginTop: 10 }}>
            <span style={{ fontWeight: 600, wordBreak: 'break-all' }}>{item.email}</span>
            <span className="row">
              <ActionButton small working={tester.working} disabled={!senderReady} onClick={() => tester.send('email:' + item.email, 'email', { to: item.email })}>Send test</ActionButton>
              <ActionButton small working={remove.working} onClick={() => drop(item.email)}>Remove</ActionButton>
            </span>
          </div>
          <TestResult result={tester.results['email:' + item.email]} />
        </div>
      ))}
      {people.data && list.length === 0 ? <Empty>No address yet.</Empty> : null}
    </Target>
  )
}

/** Telegram: the phone numbers that receive alerts. */
function TelegramTarget({ tester }) {
  const people = usePolling(() => get('/api/users'), 6000)
  const [phone, setPhone] = useState('')
  const add = useAction()
  const remove = useAction()

  const list = people.data ? people.data.users : []
  const ready = Boolean(people.data && people.data.configured)
  const bot = people.data ? people.data.bot : ''

  const submit = (event) => {
    event.preventDefault()
    add.run(async () => {
      const result = await post('/api/users', { phone, name: 'Alert recipient' })
      setPhone('')
      people.reload()
      return 'Added ' + result.phone_masked + '. Now open the bot in Telegram and press Start.'
    })
  }
  const drop = (user) => {
    if (!window.confirm('Remove ' + user.phone_masked + '? That number will stop receiving alerts.')) return
    remove.run(async () => {
      await del('/api/users/' + encodeURIComponent(user.phone))
      people.reload()
      return 'Removed ' + user.phone_masked + '.'
    })
  }

  return (
    <Target name="Telegram" description="Alerts as Telegram messages." on={list.some((user) => user.status === 'active')}>
      {!ready && people.data ? (
        <Notice kind="info">
          Telegram cannot send yet: the alert bot is not set up on this computer. Whoever runs DockerSentinel sets it
          once in the <code>.env</code> file (see <code>.env.example</code>). You can still add your number now.
        </Notice>
      ) : null}
      <form onSubmit={submit} className="row" style={{ alignItems: 'flex-end' }}>
        <div style={{ flex: '1 1 260px' }}>
          <Field label="Your phone number">
            <input className="input" type="tel" value={phone} placeholder="+91 98765 43210" onChange={(event) => setPhone(event.target.value)} required />
          </Field>
        </div>
        <ActionButton kind="primary" working={add.working} onClick={submit} disabled={phone.trim() === ''}>Add</ActionButton>
      </form>
      <p className="hint" style={{ margin: '6px 0 0' }}>With the country code, for example +91 98765 43210.</p>
      <Notice kind="error">{add.error}</Notice>
      <Notice kind="ok">{add.message}</Notice>
      {ready ? (
        <p className="small muted" style={{ margin: '10px 0 0' }}>
          After adding your number: open {bot ? <a href={'https://t.me/' + bot} target="_blank" rel="noopener noreferrer">@{bot}</a> : 'the alert bot'} in
          Telegram, press <strong>Start</strong> and share your phone number. Numbers that were not added here get nothing.
        </p>
      ) : null}
      <LoadError error={people.error} />
      <Notice kind="error">{remove.error}</Notice>
      <Notice kind="ok">{remove.message}</Notice>
      {list.map((user) => {
        const state = personStatus(user.status)
        return (
          <div key={user.phone} className="row" style={{ justifyContent: 'space-between', padding: '10px 0', borderTop: '1px solid var(--line-soft)', marginTop: 10 }}>
            <span>
              <span className="mono" style={{ fontWeight: 600 }}>{user.phone_masked}</span>{' '}
              <Lamp tone={state.tone}>{state.label}</Lamp>
            </span>
            <ActionButton small working={remove.working} onClick={() => drop(user)}>Remove</ActionButton>
          </div>
        )
      })}
      {people.data && list.length === 0 ? <Empty>No number yet.</Empty> : null}
      {list.some((user) => user.status === 'active') ? (
        <div style={{ marginTop: 6 }}>
          <ActionButton small working={tester.working} onClick={() => tester.send('telegram', 'telegram')}>Send a test message</ActionButton>
          <TestResult result={tester.results.telegram} />
        </div>
      ) : null}
    </Target>
  )
}

/** Webhook: one address that every alert is posted to. */
function WebhookTarget({ item, reload, tester }) {
  const [url, setUrl] = useState('')
  const save = useAction()
  const saved = Boolean(item && item.has_value)

  const store = (value, text) =>
    save.run(async () => {
      await put('/api/settings', { webhook_url: value })
      setUrl('')
      reload()
      return text
    })

  return (
    <Target name="Webhook" description="Slack, Discord, Teams or your own service." on={saved}>
      {item && item.external ? (
        <Notice kind="info">The webhook address is set by the environment variable {item.env}, which takes priority over this page.</Notice>
      ) : (
        <>
          <div className="row" style={{ alignItems: 'flex-end' }}>
            <div style={{ flex: '1 1 260px' }}>
              <Field label="Webhook address">
                <input className="input mono" type="url" value={url} placeholder="https://hooks.example.com/..." autoComplete="off" onChange={(event) => setUrl(event.target.value)} />
              </Field>
            </div>
            <ActionButton kind="primary" working={save.working} disabled={url.trim() === ''} onClick={() => store(url.trim(), 'Saved.')}>Save</ActionButton>
            {saved ? <ActionButton working={save.working} onClick={() => store('', 'Removed.')}>Remove</ActionButton> : null}
          </div>
          <p className="hint" style={{ margin: '6px 0 0' }}>
            {saved ? 'An address is saved (it is not shown again). Type a new one to replace it.' : 'Every alert is posted to this https:// address as JSON.'}
          </p>
          <Notice kind="error">{save.error}</Notice>
          <Notice kind="ok">{save.message}</Notice>
        </>
      )}
      {saved ? (
        <div style={{ marginTop: 10 }}>
          <ActionButton small working={tester.working} onClick={() => tester.send('webhook', 'webhook')}>Send test</ActionButton>
          <TestResult result={tester.results.webhook} />
        </div>
      ) : null}
    </Target>
  )
}

/** Which kinds of alert are sent at all. */
function KindsCard({ item, reload }) {
  const [enabled, setEnabled] = useState(() => kindsFromSetting(item ? item.value : ''))
  const save = useAction()
  const toggle = (key) => setEnabled(enabled.includes(key) ? enabled.filter((entry) => entry !== key) : [...enabled, key])

  return (
    <Card title="Notify me about" sub="Applies to every channel above.">
      <div className="form-grid" style={{ gap: '4px 32px' }}>
        {ALERT_KINDS.map(([key, name, note]) => (
          <label className="check" key={key}>
            <input type="checkbox" checked={enabled.includes(key)} onChange={() => toggle(key)} />
            <span><span style={{ fontWeight: 600 }}>{name}</span> <span className="muted small">{note}</span></span>
          </label>
        ))}
      </div>
      {enabled.length === 0 ? <Notice kind="info">All alerts are switched off. Problems are still recorded and shown in the reports.</Notice> : null}
      <div className="row" style={{ marginTop: 12 }}>
        <ActionButton kind="primary" working={save.working} onClick={() => save.run(async () => {
          await put('/api/settings', { alert_kinds: settingFromKinds(enabled) })
          reload()
          return 'Saved.'
        })}>Save</ActionButton>
      </div>
      <Notice kind="error">{save.error}</Notice>
      <Notice kind="ok">{save.message}</Notice>
    </Card>
  )
}

/** The settings page. */
export default function Settings({ status }) {
  const settings = usePolling(() => get('/api/settings'), 0)
  const tester = useTester()

  if (settings.error && !settings.data) return <div className="page"><LoadError error={settings.error} /></div>
  if (!settings.data) return <div className="page"><Loading /></div>

  const byKey = Object.fromEntries(settings.data.settings.map((item) => [item.key, item]))
  const senderReady = Boolean(status && status.system && status.system.email)

  return (
    <div className="page page-narrow" style={{ maxWidth: 960 }}>
      <h1 className="page-title" style={{ fontSize: 34, lineHeight: 1.15 }}>Settings</h1>
      <p className="page-lead">Choose where DockerSentinel sends alerts when something happens to your containers.</p>

      <div style={{ marginTop: 22 }}>
        <Card title="Send alerts to" sub="Fill in any of these. Each one is optional.">
          <EmailTarget senderReady={senderReady} tester={tester} />
          <TelegramTarget tester={tester} />
          <WebhookTarget item={byKey.webhook_url} reload={settings.reload} tester={tester} />
        </Card>
      </div>

      <KindsCard item={byKey.alert_kinds} reload={settings.reload} key={byKey.alert_kinds ? String(byKey.alert_kinds.value) : 'kinds'} />

      <section aria-label="Webhook payload" className="row" style={{ alignItems: 'flex-start', gap: '18px 32px', margin: '0 0 16px' }}>
        <div style={{ flex: '1 1 480px', minWidth: 0 }}>
          <div className="label" style={{ marginBottom: 6 }}>Example webhook payload (POST, JSON)</div>
          <pre className="mono" style={{ background: 'var(--white)', border: '1px solid var(--line)', borderRadius: 6, padding: '12px 16px', fontSize: 13, lineHeight: 1.55 }}>{EXAMPLE_PAYLOAD}</pre>
        </div>
        <div style={{ flex: '0 0 260px', fontSize: 14, lineHeight: 1.55, color: 'var(--ink-2)' }}>
          <div className="label" style={{ marginBottom: 6 }}>Delivery</div>
          Temporary problems (no connection, a busy server) are retried up to 3 times. A refusal such as 404 is not retried, because the address is wrong.
        </div>
      </section>

      <details className="card">
        <summary style={{ cursor: 'pointer', fontWeight: 700, fontSize: 17 }}>Database tools (advanced)</summary>
        <div style={{ marginTop: 14 }}><SettingsDatabase /></div>
      </details>
    </div>
  )
}

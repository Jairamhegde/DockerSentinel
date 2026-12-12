// Settings: where alerts go (desktop pop-ups and a webhook address), which kinds are sent, and the database tools.

import { useState } from 'react'
import { get, post, put } from '../api.js'
import { ActionButton, Card, Field, Lamp, Loading, LoadError, Notice } from '../components.jsx'
import { ALERT_KINDS, kindsFromSetting, settingFromKinds } from '../format.js'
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

/** Desktop: a pop-up on this computer. On unless it was switched off. */
function DesktopTarget({ item, available, reload, tester }) {
  const save = useAction()
  const on = !item || String(item.value) !== '0'

  const flip = () =>
    save.run(async () => {
      await put('/api/settings', { desktop_notifications: on ? 0 : 1 })
      reload()
      return on ? 'Desktop notifications are off.' : 'Desktop notifications are on.'
    })

  return (
    <Target name="Desktop" description="A pop-up on this computer." on={on && available}>
      {!available ? <Notice kind="info">Pop-ups need Linux with <code>notify-send</code> (the libnotify package).</Notice> : null}
      {item && item.external ? (
        <Notice kind="info">This is set by the environment variable {item.env}, which takes priority over this page.</Notice>
      ) : null}
      <div className="row">
        <ActionButton kind={on ? '' : 'primary'} working={save.working} disabled={Boolean(item && item.external)} onClick={flip}>{on ? 'Turn off' : 'Turn on'}</ActionButton>
        <ActionButton working={tester.working} disabled={!available} onClick={() => tester.send('desktop', 'desktop')}>Send test</ActionButton>
      </div>
      <Notice kind="error">{save.error}</Notice>
      <Notice kind="ok">{save.message}</Notice>
      <TestResult result={tester.results.desktop} />
    </Target>
  )
}

/** Alerts waiting for the webhook, and the ones that could not be delivered. */
function QueueStatus() {
  const queue = usePolling(() => get('/api/notify/queue'), 5000)
  const retry = useAction()
  const data = queue.data
  if (!data || data.pending + data.sent + data.failed === 0) return null

  return (
    <div style={{ marginTop: 10 }}>
      <p className="small muted">{data.sent} delivered · {data.pending} waiting · {data.failed} failed</p>
      {data.last_error ? <p className="small muted">Last problem: {data.last_error}</p> : null}
      {data.failed > 0 ? (
        <ActionButton small working={retry.working} onClick={() => retry.run(async () => {
          const result = await post('/api/notify/queue/retry')
          queue.reload()
          return 'Queued ' + result.retried + ' again.'
        })}>Retry failed</ActionButton>
      ) : null}
      <Notice kind="ok">{retry.message}</Notice>
      <Notice kind="error">{retry.error}</Notice>
    </div>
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
      <QueueStatus />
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

  return (
    <div className="page page-narrow" style={{ maxWidth: 960 }}>
      <h1 className="page-title" style={{ fontSize: 34, lineHeight: 1.15 }}>Settings</h1>
      <p className="page-lead">Choose where DockerSentinel sends alerts when something happens to your containers.</p>

      <div style={{ marginTop: 22 }}>
        <Card title="Send alerts to" sub="Desktop pop-ups are on by default. The webhook is optional.">
          <DesktopTarget item={byKey.desktop_notifications} available={Boolean(status && status.system && status.system.desktop)} reload={settings.reload} tester={tester} />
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
          Alerts are saved before sending, so none are lost in a restart. Temporary problems (no connection, a busy server) are retried for 24 hours. A refusal such as 404 is marked failed at once.
        </div>
      </section>

      <details className="card">
        <summary style={{ cursor: 'pointer', fontWeight: 700, fontSize: 17 }}>Database tools (advanced)</summary>
        <div style={{ marginTop: 14 }}><SettingsDatabase /></div>
      </details>
    </div>
  )
}

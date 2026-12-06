// Settings: alerts, email, recovery limits and data retention. Secrets are never shown again after saving.

import { useEffect, useState } from 'react'
import { get, post, put } from '../api.js'
import { ActionButton, Field, Loading, LoadError, Notice, Section } from '../components.jsx'
import { useAction } from '../hooks.js'

const GROUPS = [
  { id: 'alerts', title: 'Alerts' },
  { id: 'email', title: 'Email' },
  { id: 'recovery', title: 'Recovery and detection' },
  { id: 'data', title: 'Data' },
]

/** One setting as an input. Secrets are empty boxes: leave empty to keep, or tick "remove". */
function SettingInput({ item, value, cleared, onChange, onClear }) {
  const disabled = item.external
  const help = item.external
    ? 'Set by the environment variable ' + item.env + ', which takes priority.'
    : item.help

  if (item.secret) {
    return (
      <Field label={item.label} help={help}>
        <input
          type="password"
          autoComplete="new-password"
          value={cleared ? '' : value}
          disabled={disabled || cleared}
          placeholder={item.has_value ? 'Saved. Type to replace.' : 'Not set'}
          onChange={(event) => onChange(event.target.value)}
        />
        {item.has_value && !item.external ? (
          <label className="row">
            <input type="checkbox" checked={cleared} onChange={(event) => onClear(event.target.checked)} />
            Remove the saved value
          </label>
        ) : null}
      </Field>
    )
  }

  const numeric = item.type === 'int' || item.type === 'float'
  return (
    <Field label={item.label} help={help}>
      <input
        type={numeric ? 'number' : 'text'}
        value={value}
        disabled={disabled}
        min={item.min == null ? undefined : item.min}
        max={item.max == null ? undefined : item.max}
        step={item.type === 'float' ? 'any' : undefined}
        placeholder={item.default != null ? 'Default: ' + item.default : ''}
        onChange={(event) => onChange(event.target.value)}
      />
    </Field>
  )
}

/** The settings page. */
export default function Settings({ status, reloadStatus }) {
  const [items, setItems] = useState(null)
  const [loadError, setLoadError] = useState(null)
  const [values, setValues] = useState({})
  const [cleared, setCleared] = useState({})
  const [restartNeeded, setRestartNeeded] = useState(false)
  const save = useAction()
  const restart = useAction()

  /** Fill the form from a list of settings coming from the server. */
  const fill = (list) => {
    const fresh = {}
    for (const item of list) fresh[item.key] = item.secret ? '' : item.value === undefined || item.value === null ? '' : String(item.value)
    setItems(list)
    setValues(fresh)
    setCleared({})
  }

  useEffect(() => {
    let alive = true
    get('/api/settings')
      .then((result) => { if (alive) fill(result.settings) })
      .catch((error) => { if (alive) setLoadError(error) })
    return () => { alive = false }
  }, [])

  if (loadError) return <LoadError error={loadError} />
  if (!items) return <Loading />

  /** Send only what changed. A secret left empty is NOT sent, so it keeps its saved value. */
  const submit = () =>
    save.run(async () => {
      const updates = {}
      for (const item of items) {
        if (item.external) continue
        if (item.secret) {
          if (cleared[item.key]) updates[item.key] = ''
          else if (values[item.key] !== '') updates[item.key] = values[item.key]
        } else if (values[item.key] !== String(item.value ?? '')) {
          updates[item.key] = values[item.key]
        }
      }
      if (Object.keys(updates).length === 0) return 'Nothing to save: no setting was changed.'
      const result = await put('/api/settings', updates)
      fill(result.settings)
      setRestartNeeded(result.restart_required)
      return 'Saved.'
    })

  const restartMonitoring = () =>
    restart.run(async () => {
      const recover = status && status.watcher ? status.watcher.recover : false
      await post('/api/watcher/stop')
      const result = await post('/api/watcher/start', { recover })
      await reloadStatus()
      setRestartNeeded(false)
      return result.message
    })

  return (
    <>
      {GROUPS.map((group) => (
        <Section key={group.id} title={group.title}>
          <div className="form-grid">
            {items.filter((item) => item.group === group.id).map((item) => (
              <SettingInput
                key={item.key}
                item={item}
                value={values[item.key]}
                cleared={Boolean(cleared[item.key])}
                onChange={(value) => setValues({ ...values, [item.key]: value })}
                onClear={(flag) => setCleared({ ...cleared, [item.key]: flag })}
              />
            ))}
          </div>
        </Section>
      ))}
      <div className="row">
        <ActionButton working={save.working} kind="primary" onClick={submit}>Save settings</ActionButton>
      </div>
      <Notice kind="ok">{save.message}</Notice>
      <Notice kind="error">{save.error}</Notice>
      {restartNeeded ? (
        <Notice kind="info">
          Monitoring is running, so alert settings apply after a restart.{' '}
          <ActionButton working={restart.working} onClick={restartMonitoring}>Restart monitoring now</ActionButton>
        </Notice>
      ) : null}
      <Notice kind="ok">{restart.message}</Notice>
      <Notice kind="error">{restart.error}</Notice>
    </>
  )
}

// The two choices at the top of the home page: Monitor only, or Monitor + recover.

import { post } from '../../api.js'
import { Loading, Notice } from '../../components.jsx'
import { useAction } from '../../hooks.js'

const MODES = [
  { id: 'monitor', title: 'Monitor only', recover: false },
  { id: 'recover', title: 'Monitor + recover', recover: true },
]

const SWITCH_TEXT = {
  recover: 'Switch to Monitor + recover? Sentinel will restart, roll back or raise the memory of failed containers when that is safe.',
  monitor: 'Switch to Monitor only? Sentinel will stop changing containers.',
}

/** One card: the title, whether it is on, and one button. */
function ModeCard({ mode, on, working, onStart, onStop }) {
  return (
    <div className={'mode' + (on ? ' on' : '')}>
      <div className="mode-top">
        <h2>{mode.title}</h2>
        <span className="tag">{on ? 'Active' : 'Off'}</span>
      </div>
      {on ? (
        <button type="button" className="btn soft wide" disabled={working} onClick={onStop}>Stop</button>
      ) : (
        <button type="button" className="btn primary wide" disabled={working} onClick={() => onStart(mode)}>Start</button>
      )}
    </div>
  )
}

/** Reads the watcher state from `status`; starting and stopping go to the server. */
export default function ModeCards({ status, reloadStatus }) {
  const action = useAction()
  if (!status) return <Loading />

  const watcher = status.watcher
  const running = watcher.state === 'running'
  const activeId = running ? (watcher.recover ? 'recover' : 'monitor') : null

  const send = (path, body) =>
    action.run(async () => {
      const result = await post(path, body)
      await reloadStatus()
      return result.message
    })

  const start = (mode) => {
    if (running && !window.confirm(SWITCH_TEXT[mode.id])) return
    action.run(async () => {
      if (running) await post('/api/watcher/stop')
      const result = await post('/api/watcher/start', { recover: mode.recover })
      await reloadStatus()
      return result.message
    })
  }

  return (
    <>
      <div className="modes">
        {MODES.map((mode) => (
          <ModeCard key={mode.id} mode={mode} on={activeId === mode.id} working={action.working} onStart={start} onStop={() => send('/api/watcher/stop')} />
        ))}
      </div>
      {running && watcher.docker_ok === false ? <Notice kind="error">Waiting for Docker. Monitoring continues by itself when Docker is back.</Notice> : null}
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
    </>
  )
}

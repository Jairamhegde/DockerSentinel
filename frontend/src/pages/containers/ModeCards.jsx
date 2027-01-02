// The two choices at the top of the home page: Monitor only, or Monitor + recover.

import { get, post } from '../../api.js'
import { Loading, Notice } from '../../components.jsx'
import { useAction } from '../../hooks.js'
import { machineUrl } from '../../machines.js'

const MODES = [
  { id: 'monitor', title: 'Monitor only', recover: false, remoteOp: 'monitor' },
  { id: 'recover', title: 'Monitor + recover', recover: true, remoteOp: 'automatic' },
]

const SWITCH_TEXT = {
  recover: 'Switch to Monitor + recover? Sentinel will restart, roll back or raise the memory of failed containers when that is safe.',
  monitor: 'Switch to Monitor only? Sentinel will stop changing containers.',
}

/** One card: the title, whether it is on, and one button. */
function ModeCard({ mode, on, working, disabled, onStart, onStop }) {
  return (
    <div className={'mode' + (on ? ' on' : '')}>
      <div className="mode-top">
        <h2>{mode.title}</h2>
        <span className="tag">{on ? 'Active' : 'Off'}</span>
      </div>
      {on ? (
        <button type="button" className="btn soft wide" disabled={working || disabled} onClick={onStop}>Stop</button>
      ) : (
        <button type="button" className="btn primary wide" disabled={working || disabled} onClick={() => onStart(mode)}>Start</button>
      )}
    </div>
  )
}

function waitMs(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

/** Reads local or remote watcher state; starting and stopping go to the server. */
export default function ModeCards({ machine = 'local', machineName = 'This computer', status, reloadStatus, remoteData, reloadRemote }) {
  const action = useAction()

  if (machine !== 'local') {
    if (!remoteData) return <Loading />

    const modeName = remoteData.mode || 'off'
    const running = modeName !== 'off'
    const activeId = modeName === 'automatic' ? 'recover' : modeName === 'monitor' ? 'monitor' : null
    const allowRecovery = remoteData.allow_recovery ?? remoteData.can_recover
    const ansibleOk = remoteData.ansible !== false
    const offline = !remoteData.engine || !remoteData.docker_ok

    const stopRemote = () =>
      action.run(async () => {
        const result = await post('/api/remote/stop', { machine, name: machineName })
        await reloadRemote()
        return result.message
      })

    const startRemote = (mode) => {
      const prompt = mode.recover
        ? running
          ? `Switch "${machineName}" to Monitor + recover? Sentinel will run Ansible playbooks over SSH for eligible failures, watch memory leaks, and send alerts.`
          : `Enable Monitor + recover on "${machineName}"? Sentinel will run Ansible playbooks over SSH for eligible failures, watch memory leaks, and send alerts.`
        : running
          ? `Switch "${machineName}" to Monitor only? Sentinel will stop changing containers on this machine.`
          : ''
      if (prompt && !window.confirm(prompt)) return

      action.run(async () => {
        if (running) {
          await post('/api/remote/stop', { machine, name: machineName })
          let stopped = false
          for (let i = 0; i < 20; i += 1) {
            await waitMs(300)
            const latest = await get(machineUrl('/api/containers', machine))
            if (!latest.mode || latest.mode === 'off') {
              stopped = true
              break
            }
          }
          if (!stopped) throw new Error('Still stopping the current watcher. Try again in a moment.')
        }
        const result = await post('/api/remote/' + mode.remoteOp, {
          machine, name: machineName, engine: remoteData.engine,
        })
        await reloadRemote()
        return result.message
      })
    }

    return (
      <>
        <div className="modes">
          {MODES.map((mode) => {
            const on = activeId === mode.id
            const blocked = mode.recover
              ? (!on && (!allowRecovery || !ansibleOk || offline))
              : (!on && offline)
            return (
              <ModeCard
                key={mode.id}
                mode={mode}
                on={on}
                working={action.working}
                disabled={on ? remoteData.connection === 'stopping' : blocked}
                onStart={startRemote}
                onStop={stopRemote}
              />
            )
          })}
        </div>
        {running ? <p className="muted small" role="status" style={{ marginTop: 8 }}>{machineName}: {remoteData.connection}</p> : null}
        {allowRecovery && !ansibleOk ? <Notice kind="warning">Ansible is not installed on this computer, so remote auto-recovery is disabled. Manual restart still works.</Notice> : null}
        {!allowRecovery ? <Notice kind="warning">Remote recovery is disabled by <code>--no-recover</code>.</Notice> : null}
        <Notice kind="ok">{action.message}</Notice>
        <Notice kind="error">{action.error}</Notice>
      </>
    )
  }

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
          <ModeCard key={mode.id} mode={mode} on={activeId === mode.id} working={action.working} disabled={false} onStart={start} onStop={() => send('/api/watcher/stop')} />
        ))}
      </div>
      {running && watcher.docker_ok === false ? <Notice kind="error">Waiting for Docker. Monitoring continues by itself when Docker is back.</Notice> : null}
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
    </>
  )
}

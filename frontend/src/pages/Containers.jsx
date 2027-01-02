// Home: pick how Sentinel looks after your containers, see them, open one for its details.

import { useState } from 'react'
import { machineUrl } from '../machines.js'
import { get, post } from '../api.js'
import { Card, Empty, LoadError, Loading, Notice } from '../components.jsx'
import { containerTone, currentProblem } from '../format.js'
import { LIVE_MS, usePolling } from '../hooks.js'
import ContainerDetail from './containers/ContainerDetail.jsx'
import ContainerList from './containers/ContainerList.jsx'
import ModeCards from './containers/ModeCards.jsx'
import PredeployStrip from './containers/PredeployStrip.jsx'
import Quarantined from './containers/Quarantined.jsx'

/** The containers joined with their newest problem and newest recovery action. */
function useRows() {
  const containers = usePolling(() => get('/api/containers'), LIVE_MS)
  const tickets = usePolling(() => get('/api/tickets?limit=100'), LIVE_MS)
  const actions = usePolling(() => get('/api/actions?limit=100'), LIVE_MS)

  const list = containers.data ? containers.data.containers : []
  const allTickets = tickets.data ? tickets.data.tickets : []
  const allActions = actions.data ? actions.data.actions : []
  const now = Date.now()

  const rows = list.filter((item) => !item.archived).map((item) => {
    const newest = allTickets.find((entry) => entry.container_name === item.name) || null
    const { ticket, step } = currentProblem(item, newest, allActions)
    return { ...item, ticket, step, look: containerTone(item, ticket, step, now) }
  })
  return { containers, rows, kept: list.filter((item) => item.archived) }
}

function RemoteContainers({ machine, machineName }) {
  const result = usePolling(() => get(machineUrl('/api/containers', machine)), 10000)
  const data = result.error ? null : result.data
  const [busy, setBusy] = useState('')
  const [feedback, setFeedback] = useState(null)
  const active = result.data?.mode && result.data.mode !== 'off'
  const disabled = busy !== '' || !data?.engine || !machineName

  async function act(operation, row) {
    if (busy || !machineName) return
    if (row && !window.confirm(`Restart "${row.name}" on "${machineName}"? This starts the stopped container and checks it for four seconds.`)) return
    if (operation === 'automatic' && !window.confirm(`Enable full auto-recovery on "${machineName}"? Sentinel will run Ansible playbooks over SSH for eligible failures (restart, raise memory, rollback, pull retry, command repair), monitor memory leaks, and send alerts.`)) return
    setBusy(row?.id || operation)
    setFeedback(null)
    try {
      const response = await post('/api/remote/' + operation, {
        machine, name: machineName, engine: data?.engine, id: row?.id, container: row?.name,
      })
      setFeedback({ kind: 'info', text: response.message })
    } catch (error) {
      setFeedback({ kind: 'error', text: error.message })
    } finally {
      await result.reload()
      setBusy('')
    }
  }
  return (
    <div className="page">
      <div className="page-head">
        <h1 className="page-title">Remote containers</h1>
        <span role="status">{!result.error && !result.data ? 'Connecting…' : data?.docker_ok ? 'Online' : 'Offline'}</span>
        <button className="btn soft" type="button" onClick={result.reload}>Refresh</button>
      </div>
      <LoadError error={result.error} />
      {data?.error ? <Notice kind="error">{data.error}</Notice> : null}
      <Card title={machineName || 'Machine unavailable'}>
        {active ? (
          <div className="page-head">
            <span role="status">{result.data.mode === 'automatic' ? 'Auto-recovery ON' : 'Monitor only'} · {result.error ? 'unknown' : result.data.connection}</span>
            <button className="btn soft" type="button" disabled={!!busy || result.data.connection === 'stopping'} onClick={() => act('stop')}>Stop monitoring</button>
          </div>
        ) : (
          <div className="page-head">
            <button className="btn soft" type="button" disabled={disabled} onClick={() => act('monitor')}>Monitor only</button>
            {data?.can_recover ? <button className="btn primary" type="button" disabled={disabled || data.ansible === false} onClick={() => act('automatic')}>Monitor + auto-recover</button> : null}
          </div>
        )}
        {data?.can_recover && data.ansible === false ? <Notice kind="warning">Ansible is not installed on this computer, so remote auto-recovery is disabled. Manual restart still works.</Notice> : null}
        <p className="muted">Monitoring continues while the GUI server runs. Auto-recovery runs Ansible playbooks through the SSH tunnel (restart, memory increase, rollback, pull retry, command repair), verifies for 30 s, watches memory leaks, and sends alerts. Stop monitoring to change modes.</p>
        <a href="#/reports">View tickets and recovery history</a>
      </Card>
      {feedback ? <Notice kind={feedback.kind}>{feedback.text}</Notice> : null}
      {data?.docker_ok ? (
        <Card title={`Containers (${data.containers.length})`}>
          {!data.containers.length ? <Empty>No containers on this machine.</Empty> : (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Container</th><th>Image</th><th>State</th><th>Status</th><th>Recovery</th></tr></thead>
                <tbody>{data.containers.map((row) => (
                  <tr key={row.id}><td>{row.name}</td><td className="mono">{row.image}</td>
                    <td>{row.state}</td><td>{row.status}</td>
                    <td>{row.restartable && data.can_recover ? (
                      <button className="btn soft" type="button" disabled={disabled} onClick={() => act('restart', row)}>
                        {busy === row.id ? 'Verifying…' : 'Restart'}
                      </button>
                    ) : '—'}</td></tr>
                ))}</tbody>
              </table>
            </div>
          )}
        </Card>
      ) : null}
    </div>
  )
}

export default function Containers(props) {
  return props.machine === 'local' ? <LocalContainers {...props} /> : <RemoteContainers {...props} />
}

function LocalContainers({ status, reloadStatus }) {
  const { containers, rows, kept } = useRows()
  const [picked, setPicked] = useState(null)
  const open = rows.find((row) => row.name === picked) || null

  return (
    <div className="page">
      <h1 className="page-title">How should Sentinel look after your containers?</h1>
      <p className="muted" style={{ marginTop: 6 }}>Pick one. You can switch at any time.</p>
      <ModeCards status={status} reloadStatus={reloadStatus} />

      <LoadError error={containers.error} />
      {containers.data && containers.data.error ? <Notice kind="error">{containers.data.error}</Notice> : null}
      {!containers.data && !containers.error ? <Loading /> : null}

      {open ? (
        <ContainerDetail row={open} onBack={() => setPicked(null)} />
      ) : (
        <ContainerList rows={rows} loaded={Boolean(containers.data)} onOpen={setPicked} />
      )}

      <Quarantined kept={kept} />
      <PredeployStrip />
    </div>
  )
}

// Home: pick how Sentinel looks after your containers, see them, open one for its details.

import { useState } from 'react'
import { get } from '../api.js'
import { LoadError, Loading, Notice } from '../components.jsx'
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

export default function Containers({ status, reloadStatus }) {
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

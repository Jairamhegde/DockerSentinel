// Home: pick how Sentinel looks after your containers, see them, open one for its details.

import { useState } from 'react'
import { machineUrl } from '../machines.js'
import { get } from '../api.js'
import { LoadError, Loading, Notice } from '../components.jsx'
import { containerTone, currentProblem } from '../format.js'
import { LIVE_MS, usePolling } from '../hooks.js'
import ContainerDetail from './containers/ContainerDetail.jsx'
import ContainerList from './containers/ContainerList.jsx'
import ModeCards from './containers/ModeCards.jsx'
import PredeployStrip from './containers/PredeployStrip.jsx'
import Quarantined from './containers/Quarantined.jsx'

// Remote container listings open a short SSH tunnel, so poll slightly slower than local.
const REMOTE_CONTAINERS_MS = 3000

/** The containers joined with their newest problem and newest recovery action. */
function useRows(machine) {
  const interval = machine === 'local' ? LIVE_MS : REMOTE_CONTAINERS_MS
  const containers = usePolling(() => get(machineUrl('/api/containers', machine)), interval, [machine])
  const tickets = usePolling(() => get(machineUrl('/api/tickets?limit=100', machine)), LIVE_MS, [machine])
  const actions = usePolling(() => get(machineUrl('/api/actions?limit=100', machine)), LIVE_MS, [machine])

  const list = containers.data ? containers.data.containers : []
  const allTickets = tickets.data ? tickets.data.tickets : []
  const allActions = actions.data ? actions.data.actions : []
  const now = Date.now()

  const rows = list.filter((item) => !item.archived).map((item) => {
    const newest = allTickets.find((entry) => entry.container_name === item.name) || null
    const { ticket, step } = currentProblem(item, newest, allActions)
    return { ...item, ticket, step, look: containerTone(item, ticket, step, now) }
  })

  const reloadAll = async () => {
    await Promise.all([containers.reload(), tickets.reload(), actions.reload()])
  }

  return { containers, rows, kept: list.filter((item) => item.archived), reloadAll }
}

export default function Containers({ machine = 'local', machineName = 'This computer', status, reloadStatus }) {
  const isRemote = machine !== 'local'
  const { containers, rows, kept, reloadAll } = useRows(machine)
  const [picked, setPicked] = useState(null)
  const open = rows.find((row) => row.name === picked) || null
  const remoteData = isRemote ? containers.data : null

  return (
    <div className="page">
      <h1 className="page-title">How should Sentinel look after your containers?</h1>
      <p className="muted" style={{ marginTop: 6 }}>
        Pick one. You can switch at any time.
        {isRemote ? (
          <>
            {' · '}
            <strong>{machineName || machine}</strong>
            {remoteData ? <> · {remoteData.docker_ok ? 'Online' : 'Offline'}</> : <> · Connecting…</>}
          </>
        ) : null}
      </p>
      <ModeCards
        machine={machine}
        machineName={machineName || machine}
        status={status}
        reloadStatus={reloadStatus}
        remoteData={remoteData}
        reloadRemote={containers.reload}
      />

      <LoadError error={containers.error} />
      {containers.data && containers.data.error ? <Notice kind="error">{containers.data.error}</Notice> : null}
      {!containers.data && !containers.error ? <Loading /> : null}

      {open ? (
        <ContainerDetail
          row={open}
          onBack={() => setPicked(null)}
          machine={machine}
          machineName={machineName || machine}
          engine={remoteData?.engine || ''}
          canRecover={isRemote ? Boolean(remoteData?.can_recover) : true}
          onChanged={reloadAll}
        />
      ) : (
        <ContainerList rows={rows} loaded={Boolean(containers.data)} onOpen={setPicked} />
      )}

      <Quarantined kept={kept} />
      {!isRemote ? <PredeployStrip /> : null}
    </div>
  )
}

// Dashboard: is monitoring running, what is set up, and the state of every container.

import { get, post } from '../api.js'
import { ActionButton, Badge, Empty, Loading, LoadError, Notice, Section } from '../components.jsx'
import { describeCode, formatTime, shorten } from '../format.js'
import { useAction, usePolling } from '../hooks.js'

/** One line of the "what is set up" list. `ok` true/false, or null for "unknown". */
function Check({ ok, name, detail }) {
  const word = ok === null ? 'unknown' : ok ? 'ok' : 'missing'
  const tone = ok === null ? 'neutral' : ok ? 'good' : 'wait'
  return (
    <li>
      <span className={'badge ' + tone}>{word}</span>
      <strong>{name}</strong>
      <span className="muted">{detail}</span>
    </li>
  )
}

/** Start / stop controls and the current mode. */
function Controls({ watcher, reloadStatus }) {
  const action = useAction()
  const running = watcher.state === 'running'

  const start = (recover) =>
    action.run(async () => {
      const result = await post('/api/watcher/start', { recover })
      await reloadStatus()
      return result.message
    })
  const stop = () =>
    action.run(async () => {
      const result = await post('/api/watcher/stop')
      await reloadStatus()
      return result.message
    })

  return (
    <>
      <div className="row">
        <Badge word={running ? 'running' : 'stopped'} text={running ? 'Monitoring is ON' : 'Monitoring is OFF'} />
        {running ? (
          <Badge word={watcher.recover ? 'ok' : 'wait'} text={watcher.recover ? 'Automatic recovery' : 'Monitor only'} />
        ) : null}
        {running ? (
          <ActionButton working={action.working} onClick={stop}>Stop monitoring</ActionButton>
        ) : (
          <>
            <ActionButton working={action.working} kind="primary" onClick={() => start(false)}
              title="Diagnose and alert, but never change a container">
              Start (monitor only)
            </ActionButton>
            <ActionButton working={action.working} onClick={() => start(true)}
              title="Also restart, roll back or raise memory for safe failures">
              Start with automatic recovery
            </ActionButton>
          </>
        )}
      </div>
      <Notice kind="ok">{action.message}</Notice>
      <Notice kind="error">{action.error}</Notice>
      {!running ? (
        <p className="muted">
          "Monitor only" never changes a container. "Automatic recovery" restarts, rolls back or raises the memory limit
          of failed containers when it is safe, and tells you when a person is needed.
        </p>
      ) : null}
    </>
  )
}

/** Health of the background parts (shown while monitoring runs). */
function Components({ watcher }) {
  const names = Object.keys(watcher.components || {})
  if (watcher.state !== 'running' || names.length === 0) return null
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Part</th><th>Running</th><th>Restarted</th><th>Last problem</th></tr></thead>
        <tbody>
          {names.map((name) => {
            const info = watcher.components[name]
            return (
              <tr key={name}>
                <td>{name}</td>
                <td><Badge word={info.alive ? 'running' : 'failed'} text={info.alive ? 'yes' : 'no'} /></td>
                <td>{info.restarts}</td>
                <td className="muted">{shorten(info.last_error, 120)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

/**
 * What Sentinel did about a ticket: the newest recovery action for the same
 * container that happened after the problem was detected, or null if none.
 * `actions` is newest first, as the server sends it.
 */
function outcomeOf(ticket, actions) {
  return actions.find((item) => item.container === ticket.container_name && item.at >= ticket.detected_at) || null
}

/** The latest problems, each with what Sentinel did about it. */
function RecentProblems({ tickets, actions }) {
  const rows = tickets.data ? tickets.data.tickets : []
  const done = actions.data ? actions.data.actions : []
  return (
    <Section title="Recent problems" actions={<button className="button" onClick={() => { window.location.hash = '#/tickets' }}>All problems</button>}>
      <LoadError error={tickets.error} />
      {!tickets.data && !tickets.error ? <Loading /> : null}
      {tickets.data && rows.length === 0 ? <Empty>No problems so far. Containers that fail will appear here.</Empty> : null}
      {rows.length > 0 ? (
        <div className="table-wrap">
          <table>
            <thead><tr><th>When</th><th>Container</th><th>Problem</th><th>What Sentinel did</th></tr></thead>
            <tbody>
              {rows.map((ticket) => {
                const outcome = outcomeOf(ticket, done)
                return (
                  <tr key={ticket.id}>
                    <td className="muted">{formatTime(ticket.detected_at)}</td>
                    <td>{ticket.container_name}</td>
                    <td>
                      <Badge word="failed" text={ticket.trigger} />
                      <div className="muted">{shorten(ticket.cause, 90)}</div>
                    </td>
                    <td>
                      {outcome ? (
                        <>
                          <Badge word={outcome.result} text={describeCode(outcome.result)} />
                          <div className="muted">{describeCode(outcome.action)}</div>
                        </>
                      ) : (
                        <span className="muted">No action yet (or it needs a person)</span>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      ) : null}
    </Section>
  )
}

/** The dashboard page. */
export default function Dashboard({ status, statusError, reloadStatus }) {
  const containers = usePolling(() => get('/api/containers'), 5000)
  const events = usePolling(() => get('/api/events?limit=8'), 4000)
  const tickets = usePolling(() => get('/api/tickets?limit=5'), 4000)
  const actions = usePolling(() => get('/api/actions?limit=30'), 4000)

  if (!status) return statusError ? <LoadError error={statusError} /> : <Loading />

  const watcher = status.watcher
  const system = status.system
  const dockerOk = containers.data ? containers.data.docker_ok : watcher.docker_ok

  return (
    <>
      <Section title="Monitoring">
        <Controls watcher={watcher} reloadStatus={reloadStatus} />
        <Components watcher={watcher} />
      </Section>

      <RecentProblems tickets={tickets} actions={actions} />

      <Section title="What is set up">
        <ul className="checks">
          <Check ok={dockerOk === undefined ? null : dockerOk} name="Docker"
            detail={dockerOk === false ? 'Not reachable. Start Docker; Sentinel keeps trying.' : 'Connected'} />
          <Check ok={system.ansible} name="Ansible (automatic recovery)"
            detail={system.ansible ? 'Installed' : 'Not installed: monitor-only works, recovery steps will fail.'} />
          <Check ok={system.telegram} name="Telegram alerts"
            detail={system.telegram ? system.users + ' registered user(s)' : 'Add a bot token in Settings.'} />
          <Check ok={system.email} name="Email alerts" detail={system.email ? 'Configured' : 'Optional: set in Settings.'} />
          <Check ok={system.webhook} name="Webhook" detail={system.webhook ? 'Configured' : 'Optional: set in Settings.'} />
        </ul>
        <p className="muted">Data is kept in <code>{system.database.path}</code> until you remove it.</p>
        <Notice kind="error">{system.database_warning}</Notice>
      </Section>

      <Section title="Containers" actions={<button className="button" onClick={containers.reload}>Refresh</button>}>
        <LoadError error={containers.error} />
        {containers.data && containers.data.error ? <Notice kind="error">{containers.data.error}</Notice> : null}
        {containers.data && containers.data.containers.length === 0 && containers.data.docker_ok ? (
          <Empty>No containers found.</Empty>
        ) : null}
        {containers.data && containers.data.containers.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Name</th><th>Image</th><th>State</th><th>Status</th><th>Last good run</th></tr></thead>
              <tbody>
                {containers.data.containers.map((container) => (
                  <tr key={container.id}>
                    <td>
                      {container.name}
                      {container.archived ? <> <Badge word="paused" text="kept for debugging" /></> : null}
                    </td>
                    <td className="muted">{shorten(container.image, 40)}</td>
                    <td>
                      <Badge word={container.health || container.state} text={container.state} />
                      {container.health ? <> <Badge word={container.health} /></> : null}
                    </td>
                    <td className="muted">{container.status}</td>
                    <td className="muted">{formatTime(container.last_good) || 'not yet'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        {!containers.data && !containers.error ? <Loading /> : null}
      </Section>

      <Section title="Latest activity">
        {events.data && events.data.events.length === 0 ? <Empty>Nothing has happened yet.</Empty> : null}
        {events.data && events.data.events.length > 0 ? (
          <div className="table-wrap">
            <table>
              <tbody>
                {events.data.events.map((event) => (
                  <tr key={event.id}>
                    <td className="muted">{formatTime(event.at)}</td>
                    <td><Badge word={event.level} /></td>
                    <td>{shorten(event.message, 160)}</td>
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

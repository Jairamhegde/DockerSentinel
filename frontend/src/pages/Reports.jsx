// Recovery reports: every diagnosed problem (a list), and one report in full (your "recovery report" screen).

import { machineUrl } from '../machines.js'
import { get } from '../api.js'
import DockerfileView from '../DockerfileView.jsx'
import HealthFix from '../HealthFix.jsx'
import QuickFix from '../QuickFix.jsx'
import SourceAdd from '../SourceAdd.jsx'
import { Card, CopyLine, Empty, Lamp, Loading, LoadError } from '../components.jsx'
import { archivedOwner, formatTime, parseChange, plainText, resultLabel, resultTone, sentence, shorten, splitFindings, stepTitle } from '../format.js'
import { LIVE_MS, usePolling } from '../hooks.js'

/** The actions Sentinel took for one ticket: those for the same container after it was detected. */
function stepsFor(ticket, actions) {
  return actions
    .filter((item) => item.container === ticket.container_name && item.at >= ticket.detected_at)
    .sort((a, b) => a.id - b.id)
}

/** The list of reports and the history of every recovery action. */
function ReportList({ machine }) {
  const tickets = usePolling(() => get(machineUrl('/api/tickets?limit=200', machine)), LIVE_MS)
  const actions = usePolling(() => get(machineUrl('/api/actions?limit=200', machine)), LIVE_MS)
  const rows = tickets.data ? tickets.data.tickets : []
  const steps = actions.data ? actions.data.actions : []

  return (
    <div className="page">
      <div className="page-head">
        <h1 className="page-title">Recovery reports</h1>
        <span className="muted small">What went wrong, what changed, and what Sentinel did about it.</span>
      </div>

      <Card title="Reports">
        <LoadError error={tickets.error} />
        {!tickets.data && !tickets.error ? <Loading /> : null}
        {tickets.data && rows.length === 0 ? <Empty>No problems have been recorded yet. A report is created whenever a container fails.</Empty> : null}
        {rows.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Report</th><th>Detected</th><th>Container</th><th>Problem</th><th>Outcome</th></tr></thead>
              <tbody>
                {rows.map((ticket) => {
                  const last = stepsFor(ticket, steps).pop()
                  return (
                    <tr key={ticket.id} className="pick" onClick={() => { window.location.hash = '#/reports/' + ticket.id }}>
                      <td><a href={'#/reports/' + ticket.id} style={{ fontWeight: 600 }}>#{ticket.id}</a></td>
                      <td className="muted" style={{ whiteSpace: 'nowrap' }}>{formatTime(ticket.detected_at)}</td>
                      <td style={{ fontWeight: 600 }}>{ticket.container_name}</td>
                      <td>
                        <div>{sentence(ticket.trigger)}</div>
                        <div className="muted small">{shorten(ticket.cause, 110)}</div>
                      </td>
                      <td>{last ? <Lamp tone={resultTone(last.result)}>{resultLabel(last.result)}</Lamp> : <span className="muted small">No action</span>}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        ) : null}
      </Card>

      <Card title="Recovery history" sub="Every action Sentinel took, or only suggested when monitoring was read-only.">
        <LoadError error={actions.error} />
        {actions.data && steps.length === 0 ? <Empty>No recovery actions yet.</Empty> : null}
        {steps.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>When</th><th>Container</th><th>Action</th><th>Attempt</th><th>Result</th><th>Details</th></tr></thead>
              <tbody>
                {steps.map((item) => (
                  <tr key={item.id}>
                    <td className="muted" style={{ whiteSpace: 'nowrap' }}>{formatTime(item.at)}</td>
                    <td style={{ fontWeight: 600 }}>{item.container}</td>
                    <td>{stepTitle(item)}</td>
                    <td>{item.attempt || ''}</td>
                    <td><Lamp tone={resultTone(item.result)}>{resultLabel(item.result)}</Lamp></td>
                    <td className="muted">{plainText(item.detail)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Card>
    </div>
  )
}

/** One report in full. */
function Report({ id, machine }) {
  const detail = usePolling(() => get(machineUrl('/api/tickets/' + id, machine)), 0, [id])
  const actions = usePolling(() => get(machineUrl('/api/actions?limit=200', machine)), LIVE_MS)
  const containers = usePolling(() => machine === 'local' ? get('/api/containers') : { containers: [] }, machine === 'local' ? LIVE_MS : 0)

  if (detail.error && !detail.data) {
    return (
      <div className="page page-narrow">
        <a href="#/reports" style={{ fontWeight: 600, fontSize: 14 }}>Back to reports</a>
        <div style={{ marginTop: 14 }}><LoadError error={detail.error} /></div>
      </div>
    )
  }
  if (!detail.data) return <div className="page page-narrow"><Loading /></div>

  const ticket = detail.data.ticket
  const { change, others } = splitFindings(ticket.findings)
  const steps = stepsFor(ticket, actions.data ? actions.data.actions : [])
  const kept = (containers.data ? containers.data.containers : [])
    .filter((item) => archivedOwner(item.name) === ticket.container_name)
    .sort((a, b) => (a.name < b.name ? 1 : -1))[0]
  const fixes = others.filter((item) => item.fix)

  return (
    <div className="page page-narrow">
      <a href="#/reports" style={{ fontWeight: 600, fontSize: 14 }}>Back to reports</a>
      <article className="paper" style={{ marginTop: 14 }}>
        <header>
          <div className="label" style={{ fontSize: 13 }}>DockerSentinel / Report #{ticket.id}</div>
          <h1 className="report-title">Recovery report</h1>
        </header>

        <dl className="kv" style={{ marginTop: 22 }}>
          <div><dt>Container</dt><dd>{ticket.container_name}</dd></div>
          <div><dt>Image</dt><dd className="mono" style={{ fontSize: 15, fontWeight: 500, paddingTop: 2 }}>{ticket.image}</dd></div>
          <div><dt>Problem</dt><dd style={{ fontSize: 16 }}>{sentence(ticket.trigger)}</dd></div>
          <div><dt>Detected</dt><dd style={{ fontSize: 16 }}>{formatTime(ticket.detected_at)}, exit code {ticket.exit_code}{ticket.oom_killed ? ', out of memory' : ''}</dd></div>
        </dl>

        <section>
          <h2 className="step">1. Diagnosis</h2>
          {others.length === 0 ? <p>No cause was found. Read the container logs below.</p> : null}
          {others.map((item, index) => (
            <p key={index} style={{ marginTop: index ? 10 : 0, fontSize: 16, lineHeight: 1.55 }}>{item.cause}</p>
          ))}
          {ticket.error ? <pre className="mono small" style={{ marginTop: 10, color: 'var(--ink-2)' }}>{shorten(ticket.error, 400)}</pre> : null}
        </section>

        {change ? (
          <section>
            <h2 className="step">2. Changes since last working version</h2>
            <p className="muted small" style={{ marginBottom: 8 }}>{change.cause}</p>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Item</th><th>Before</th><th>Now</th></tr></thead>
                <tbody>
                  {change.details.map((line, index) => {
                    const row = parseChange(line)
                    return row.item === 'Change' ? (
                      <tr key={index}><td style={{ fontWeight: 600 }}>Change</td><td colSpan={2}>{row.now}</td></tr>
                    ) : (
                      <tr key={index}>
                        <td style={{ fontWeight: 600 }}>{row.item}</td>
                        <td className="mono small" style={{ color: 'var(--ink-2)', wordBreak: 'break-all' }}>{row.before}</td>
                        <td className="mono small" style={{ fontWeight: 600, wordBreak: 'break-all' }}>{row.now}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}

        {machine === 'local' ? <>
        <section>
          <h2 className="step">Dockerfile: before and now</h2>
          <DockerfileView id={ticket.id} />
        </section>
        </> : null}

        <section>
          <h2 className="step">{change ? '3' : '2'}. Suggested fix</h2>
          {fixes.length === 0 ? <p>No specific fix is known for this problem. The container logs below are the best place to start.</p> : null}
          {fixes.map((item, index) => (
            <div key={index} style={{ marginTop: index ? 16 : 0 }}>
              <p style={{ fontSize: 16, lineHeight: 1.55 }}>{item.fix}</p>
              {item.command ? <div style={{ marginTop: 10 }}><CopyLine text={item.command} /></div> : null}
            </div>
          ))}
        {machine === 'local' ? <>
          <QuickFix ticket={ticket} />
          <SourceAdd id={ticket.id} />
          {ticket.trigger === 'unhealthy' ? <HealthFix id={ticket.id} /> : null}
        </> : null}
        </section>

        <section>
          <h2 className="step">{change ? '4' : '3'}. Recovery steps taken</h2>
          {steps.length === 0 ? (
            <p>No automatic action was taken. Either monitoring was read-only, or a person has to decide.</p>
          ) : (
            <ol className="steps">
              {steps.map((item, index) => (
                <li key={item.id}>
                  <span style={{ fontWeight: 700, fontSize: 14, color: 'var(--muted)' }}>{index + 1}.</span>
                  <div>
                    <div style={{ fontWeight: 600 }}>{stepTitle(item)}</div>
                    <div className="small" style={{ color: 'var(--ink-2)', marginTop: 2 }}>{plainText(item.detail)}</div>
                  </div>
                  <Lamp tone={resultTone(item.result)}>{resultLabel(item.result)}</Lamp>
                </li>
              ))}
            </ol>
          )}
          {kept ? (
            <div style={{ marginTop: 12, border: '1px solid var(--line)', borderRadius: 8, padding: '12px 16px' }}>
              <div style={{ fontWeight: 700 }}>Quarantined container</div>
              <div className="small" style={{ color: 'var(--ink-2)', margin: '4px 0 6px' }}>The failed container was kept for inspection. It will not restart automatically.</div>
              <code>docker logs {kept.name}</code>
            </div>
          ) : null}
        </section>

        <section>
          <h2 className="step">{change ? '5' : '4'}. Container logs</h2>
          {ticket.logs ? <pre className="codebox">{ticket.logs}</pre> : <p className="muted">No logs were captured.</p>}
        </section>
      </article>
    </div>
  )
}

/** The recovery reports page: the list, or one report when an id is in the address. */
export default function Reports({ param, machine }) {
  return /^\d+$/.test(param) ? <Report machine={machine} id={param} key={param} /> : <ReportList machine={machine} />
}

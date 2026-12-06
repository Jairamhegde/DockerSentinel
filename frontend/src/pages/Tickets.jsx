// Problems: every failure Sentinel diagnosed. Click one to see the cause, the fix and the last log lines.

import { useState } from 'react'
import { get } from '../api.js'
import { Badge, Empty, Loading, LoadError, Section } from '../components.jsx'
import { formatTime, shorten } from '../format.js'
import { usePolling } from '../hooks.js'

/** Copy text to the clipboard; silently does nothing where the browser forbids it. */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text)
  } catch (error) {
    // not available here: the command stays visible so it can be copied by hand
  }
}

/** The full detail of one ticket. */
function TicketDetail({ id }) {
  const detail = usePolling(() => get('/api/tickets/' + id), 0, [id])

  if (detail.error && !detail.data) return <LoadError error={detail.error} />
  if (!detail.data) return <Loading />

  const ticket = detail.data.ticket
  return (
    <Section title={'Ticket #' + ticket.id + ' - ' + ticket.container_name}>
      <p>
        <Badge word="failed" text={ticket.trigger} /> <span className="muted">{formatTime(ticket.detected_at)}</span>
      </p>
      <p className="muted">
        Image <code>{ticket.image}</code> · exit code {ticket.exit_code}
        {ticket.oom_killed ? ' · killed: out of memory' : ''}
      </p>
      {ticket.error ? <pre>{ticket.error}</pre> : null}

      <h3>What went wrong and how to fix it</h3>
      {ticket.findings.length === 0 ? <Empty>No cause was found. Read the log below.</Empty> : null}
      {ticket.findings.map((finding, index) => (
        <div className="fact" key={index} style={{ marginBottom: 8 }}>
          <div className="value">{finding.cause}</div>
          <div>{finding.fix}</div>
          {finding.command ? (
            <div className="row">
              <pre style={{ flex: 1 }}>{finding.command}</pre>
              <button className="button" onClick={() => copyText(finding.command)}>Copy</button>
            </div>
          ) : null}
        </div>
      ))}

      <h3>Last log lines</h3>
      {ticket.logs ? <pre>{ticket.logs}</pre> : <Empty>No logs were captured.</Empty>}
    </Section>
  )
}

/** The problems page. */
export default function Tickets() {
  const list = usePolling(() => get('/api/tickets?limit=100'), 5000)
  const [selected, setSelected] = useState(null)

  return (
    <div className="split">
      <Section title="Recent problems">
        <LoadError error={list.error} />
        {!list.data && !list.error ? <Loading /> : null}
        {list.data && list.data.tickets.length === 0 ? <Empty>No problems saved yet.</Empty> : null}
        {list.data && list.data.tickets.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>#</th><th>Container</th><th>Problem</th><th>When</th></tr></thead>
              <tbody>
                {list.data.tickets.map((ticket) => (
                  <tr key={ticket.id} className={'clickable' + (ticket.id === selected ? ' selected' : '')}
                    onClick={() => setSelected(ticket.id)}>
                    <td>{ticket.id}</td>
                    <td>{ticket.container_name}</td>
                    <td>
                      <Badge word="failed" text={ticket.trigger} />
                      <div className="muted">{shorten(ticket.cause, 80)}</div>
                    </td>
                    <td className="muted">{formatTime(ticket.detected_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Section>
      {selected ? <TicketDetail id={selected} key={selected} /> : <Section title="Details"><Empty>Select a problem on the left.</Empty></Section>}
    </div>
  )
}

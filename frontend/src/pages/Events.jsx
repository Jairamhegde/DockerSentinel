// Event log: everything Sentinel reports while it runs, newest first.

import { useState } from 'react'
import { machineUrl } from '../machines.js'
import { get } from '../api.js'
import { Card, Empty, Loading, LoadError } from '../components.jsx'
import { formatTime, plainText, sentence } from '../format.js'
import { LIVE_MS, usePolling } from '../hooks.js'

const LEVELS = ['all', 'info', 'warning', 'error', 'ticket', 'alert']

/** The event log page. */
export default function Events({ machine }) {
  const events = usePolling(() => get(machineUrl('/api/events?limit=300', machine)), LIVE_MS)
  const [level, setLevel] = useState('all')

  const shown = events.data ? events.data.events.filter((event) => level === 'all' || event.level === level) : []

  return (
    <div className="page">
      <div className="page-head">
        <h1 className="page-title">Event log</h1>
        <a href="#/containers" style={{ fontWeight: 600, fontSize: 14 }}>Back to containers</a>
      </div>
      <Card
        actions={
          <label className="row small">
            Show
            <select className="input" style={{ width: 140, minHeight: 36 }} value={level} onChange={(event) => setLevel(event.target.value)}>
              {LEVELS.map((item) => <option key={item} value={item}>{sentence(item)}</option>)}
            </select>
          </label>
        }
      >
        <LoadError error={events.error} />
        {!events.data && !events.error ? <Loading /> : null}
        {events.data && shown.length === 0 ? <Empty>Nothing to show.</Empty> : null}
        {shown.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Time</th><th>Level</th><th>From</th><th>Message</th></tr></thead>
              <tbody>
                {shown.map((event) => (
                  <tr key={event.id}>
                    <td className="muted" style={{ whiteSpace: 'nowrap' }}>{formatTime(event.at)}</td>
                    <td>{sentence(event.level)}</td>
                    <td className="muted">{event.source}</td>
                    <td style={{ wordBreak: 'break-word' }}>{plainText(event.message)}</td>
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

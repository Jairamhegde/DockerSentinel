// Activity log: everything Sentinel reports while it runs (newest first).

import { useState } from 'react'
import { get } from '../api.js'
import { Badge, Empty, Loading, LoadError, Section } from '../components.jsx'
import { formatTime } from '../format.js'
import { usePolling } from '../hooks.js'

const LEVELS = ['all', 'info', 'warning', 'error', 'ticket', 'alert']

/** The activity log page. */
export default function Activity() {
  const events = usePolling(() => get('/api/events?limit=300'), 3000)
  const [level, setLevel] = useState('all')

  const shown = events.data ? events.data.events.filter((event) => level === 'all' || event.level === level) : []

  return (
    <Section
      title="Activity"
      actions={
        <label className="row">
          Show
          <select value={level} onChange={(event) => setLevel(event.target.value)}>
            {LEVELS.map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
        </label>
      }
    >
      <LoadError error={events.error} />
      {!events.data && !events.error ? <Loading /> : null}
      {events.data && shown.length === 0 ? <Empty>Nothing to show.</Empty> : null}
      {shown.length > 0 ? (
        <div className="table-wrap log">
          <table>
            <thead><tr><th>Time</th><th>Level</th><th>From</th><th>Message</th></tr></thead>
            <tbody>
              {shown.map((event) => (
                <tr key={event.id}>
                  <td className="muted">{formatTime(event.at)}</td>
                  <td><Badge word={event.level} /></td>
                  <td className="muted">{event.source}</td>
                  <td className="msg">{event.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </Section>
  )
}

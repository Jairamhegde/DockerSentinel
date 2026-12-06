// Recovery history: every action Sentinel took (or only suggested) and how it ended.

import { get } from '../api.js'
import { Badge, Empty, Loading, LoadError, Section } from '../components.jsx'
import { describeCode, formatTime } from '../format.js'
import { usePolling } from '../hooks.js'

/** The recovery history page. */
export default function Recovery() {
  const actions = usePolling(() => get('/api/actions?limit=200'), 4000)

  return (
    <Section title="What Sentinel did">
      <p className="muted">
        "Suggested only" means monitor-only mode was on, so nothing was changed. "Needs a human" means Sentinel
        stopped on purpose because repeating the repair would not help.
      </p>
      <LoadError error={actions.error} />
      {!actions.data && !actions.error ? <Loading /> : null}
      {actions.data && actions.data.actions.length === 0 ? <Empty>No recovery actions yet.</Empty> : null}
      {actions.data && actions.data.actions.length > 0 ? (
        <div className="table-wrap">
          <table>
            <thead><tr><th>When</th><th>Container</th><th>Action</th><th>Attempt</th><th>Result</th><th>Details</th></tr></thead>
            <tbody>
              {actions.data.actions.map((item) => (
                <tr key={item.id}>
                  <td className="muted">{formatTime(item.at)}</td>
                  <td>{item.container}</td>
                  <td>{describeCode(item.action)}</td>
                  <td>{item.attempt || ''}</td>
                  <td><Badge word={item.result} text={describeCode(item.result)} /></td>
                  <td className="muted">{item.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </Section>
  )
}

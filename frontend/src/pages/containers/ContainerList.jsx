// "Your containers": a filter (All / Running / Stopped) and one tile per container.

import { useState } from 'react'
import { Empty, Lamp } from '../../components.jsx'
import { shorten } from '../../format.js'

const FILTERS = [
  { id: 'all', label: 'All' },
  { id: 'running', label: 'Running' },
  { id: 'stopped', label: 'Stopped' },
]

/** Running and restarting containers count as running; everything else is stopped. */
export function isUp(row) {
  return row.state === 'running' || row.state === 'restarting'
}

function Tile({ row, onOpen }) {
  return (
    <button type="button" className={'tile' + (isUp(row) ? '' : ' stopped')} onClick={() => onOpen(row.name)}>
      <div className="tile-band">{row.name}</div>
      <div className="tile-body">
        <div className="tile-image mono">{shorten(row.image, 44)}</div>
        <div className="tile-foot">
          <Lamp tone={row.look.tone}>{row.look.lamp}</Lamp>
          <span className="tile-status">{row.status}</span>
        </div>
      </div>
    </button>
  )
}

/** `rows` are containers with their `look`; `onOpen(name)` is called when one is clicked. */
export default function ContainerList({ rows, loaded, onOpen }) {
  const [filter, setFilter] = useState('all')
  const shown = rows.filter((row) => filter === 'all' || (filter === 'running') === isUp(row))

  return (
    <section className="section">
      <div className="page-head">
        <h2 style={{ fontWeight: 700, fontSize: 20 }}>Your containers</h2>
        <div className="filters" role="group" aria-label="Filter containers">
          {FILTERS.map((item) => (
            <button key={item.id} type="button" aria-pressed={filter === item.id} onClick={() => setFilter(item.id)}>{item.label}</button>
          ))}
        </div>
      </div>
      {loaded && shown.length === 0 ? <Empty>No containers to show.</Empty> : null}
      <div className="tiles">
        {shown.map((row) => <Tile key={row.id} row={row} onOpen={onOpen} />)}
      </div>
    </section>
  )
}

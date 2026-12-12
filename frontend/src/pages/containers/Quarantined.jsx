// Failed containers kept for inspection after a rollback. Shown only when there is one.

import { archivedOwner } from '../../format.js'

export default function Quarantined({ kept }) {
  if (kept.length === 0) return null
  return (
    <section className="section card" aria-label="Quarantined containers" style={{ marginBottom: 0 }}>
      <h2>Quarantined containers</h2>
      <p className="card-sub">Failed containers kept for inspection. They will not restart automatically.</p>
      {kept.map((item) => (
        <div key={item.id} style={{ marginTop: 12 }}>
          <code>docker logs {item.name}</code>
          <p className="muted small" style={{ marginTop: 4 }}>{archivedOwner(item.name) ? 'Kept from ' + archivedOwner(item.name) + '.' : ''}</p>
        </div>
      ))}
    </section>
  )
}

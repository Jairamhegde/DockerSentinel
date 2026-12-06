// The page frame: side menu, connection warning, and the page chosen in the address (#/tickets ...).

import { useEffect, useState } from 'react'
import { get, hasToken, initToken } from './api.js'
import { usePolling } from './hooks.js'
import Dashboard from './pages/Dashboard.jsx'
import Tickets from './pages/Tickets.jsx'
import Recovery from './pages/Recovery.jsx'
import Activity from './pages/Activity.jsx'
import People from './pages/People.jsx'
import Settings from './pages/Settings.jsx'
import Database from './pages/Database.jsx'

// The token must be read before anything calls the API.
initToken()

const PAGES = [
  { id: 'dashboard', label: 'Dashboard', component: Dashboard },
  { id: 'tickets', label: 'Problems', component: Tickets },
  { id: 'recovery', label: 'Recovery history', component: Recovery },
  { id: 'activity', label: 'Activity log', component: Activity },
  { id: 'people', label: 'People & alerts', component: People },
  { id: 'settings', label: 'Settings', component: Settings },
  { id: 'database', label: 'Database', component: Database },
]

/** Which page the address asks for ("#/tickets" -> "tickets"); the dashboard if unknown. */
function pageFromHash(hash) {
  const id = String(hash || '').replace(/^#\/?/, '').split(/[/?&]/)[0]
  return PAGES.some((page) => page.id === id) ? id : 'dashboard'
}

/** Shown when this browser tab has no access token (the link from "sentinel gui" was not used). */
function AccessNeeded() {
  return (
    <div className="main">
      <h1>DockerSentinel</h1>
      <div className="card">
        <h2>Open the link from the terminal</h2>
        <p>
          This page needs the private access link that <code>sentinel gui</code> prints when it starts. It looks like
          <code> http://127.0.0.1:8765/#token=…</code>. Copy that whole address into this browser.
        </p>
      </div>
    </div>
  )
}

/** The whole application. */
export default function App() {
  const [page, setPage] = useState(() => pageFromHash(window.location.hash))
  const status = usePolling(() => get('/api/status'), 3000)

  useEffect(() => {
    const onChange = () => setPage(pageFromHash(window.location.hash))
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])

  if (!hasToken()) return <AccessNeeded />

  const current = PAGES.find((item) => item.id === page)
  const Page = current.component

  let banner = null
  if (status.error && status.error.status === 0) {
    banner = 'Lost connection to DockerSentinel. Is "sentinel gui" still running? Retrying…'
  } else if (status.error && status.error.status === 401) {
    banner = 'The access token was not accepted. Open the newest link printed by "sentinel gui".'
  }

  return (
    <>
      {banner ? <div className="banner" role="alert">{banner}</div> : null}
      <div className="layout">
        <aside className="sidebar">
          <div className="brand">DockerSentinel</div>
          <nav className="nav" aria-label="Pages">
            {PAGES.map((item) => (
              <button
                key={item.id}
                className={item.id === page ? 'active' : ''}
                aria-current={item.id === page ? 'page' : undefined}
                onClick={() => { window.location.hash = '#/' + item.id }}
              >
                {item.label}
              </button>
            ))}
          </nav>
        </aside>
        <main className="main">
          <h1>{current.label}</h1>
          <Page status={status.data} statusError={status.error} reloadStatus={status.reload} />
        </main>
      </div>
    </>
  )
}

// The page frame: header (logo left, the four main pages in the centre, event log right), a connection warning, and the page chosen in the address.

import { useEffect, useState } from 'react'
import { get, hasToken, initToken } from './api.js'
import { LIVE_MS, usePolling } from './hooks.js'
import Containers from './pages/Containers.jsx'
import Reports from './pages/Reports.jsx'
import Check from './pages/Check.jsx'
import Fixes from './pages/Fixes.jsx'
import Settings from './pages/Settings.jsx'
import Events from './pages/Events.jsx'

// The token must be read before anything calls the API.
initToken()

const NAV = [
  { id: 'containers', label: 'Home', component: Containers },
  { id: 'reports', label: 'Recovery reports', component: Reports },
  { id: 'fixes', label: 'Source fixes', component: Fixes },
  { id: 'check', label: 'Pre-deploy check', component: Check },
  { id: 'settings', label: 'Settings', component: Settings },
]
const PAGES = [...NAV, { id: 'events', label: 'Event log', component: Events }]

// Addresses from the first version of the interface keep working.
const OLD_NAMES = { dashboard: 'containers', tickets: 'reports', recovery: 'reports', activity: 'events', people: 'settings', database: 'settings' }

/** "#/reports/38" -> { page: "reports", param: "38" }; an unknown address shows the containers. */
export function parseRoute(hash) {
  const parts = String(hash || '').replace(/^#\/?/, '').split(/[/?&]/)
  const name = OLD_NAMES[parts[0]] || parts[0]
  const page = PAGES.some((item) => item.id === name) ? name : 'containers'
  return { page, param: parts[1] || '' }
}

/** Shown when this browser tab has no access token (the link from "sentinel gui" was not used). */
function AccessNeeded() {
  return (
    <div className="page page-narrow">
      <h1 className="page-title">DockerSentinel</h1>
      <div className="card" style={{ marginTop: 16 }}>
        <h2>Open the link from the terminal</h2>
        <p style={{ marginTop: 8 }}>
          This page needs the private access link that <code>sentinel gui</code> prints when it starts. It looks like{' '}
          <code>http://127.0.0.1:8765/#token=…</code>. Copy that whole address into this browser.
        </p>
      </div>
    </div>
  )
}

/** The whole application. */
export default function App() {
  const [route, setRoute] = useState(() => parseRoute(window.location.hash))
  const [machine, setMachine] = useState('local')
  const machines = usePolling(() => get('/api/hosts'), 10000)
  const machineName = machines.data?.hosts.find((host) => host.id === machine)?.name
  const status = usePolling(() => get('/api/status'), LIVE_MS)

  useEffect(() => {
    const onChange = () => {
      setRoute(parseRoute(window.location.hash))
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])

  if (!hasToken()) return <AccessNeeded />

  const current = PAGES.find((item) => item.id === route.page)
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
      <header className="header">
        <div className="header-inner">
          <a href="#/containers" className="brand" aria-label="DockerSentinel home">Docker<span>Sentinel</span></a>
          <nav className="nav" aria-label="Pages">
            {NAV.map((item) => (
              <a key={item.id} href={'#/' + item.id} aria-current={item.id === route.page ? 'page' : undefined}>
                {item.label}
              </a>
            ))}
          </nav>
          <div className="header-side">
            <a href="#/events" aria-current={route.page === 'events' ? 'page' : undefined}>Event log</a>
          </div>
        </div>
      </header>
      <main>
        {['containers', 'reports', 'events'].includes(route.page) ? (
          <div className="machine-picker">
            <label htmlFor="machine">Machine</label>
            <select id="machine" value={machine} onChange={(event) => {
              setMachine(event.target.value)
              if (route.param) window.location.hash = '#/' + route.page
            }}>
              {(machines.data?.hosts || [{ id: 'local', name: 'This computer' }]).map((host) =>
                <option key={host.id} value={host.id}>{host.name}</option>)}
              {machine !== 'local' && !machines.data?.hosts.some((host) => host.id === machine) ?
                <option value={machine}>Unavailable machine</option> : null}
            </select>
            {machines.error ? <span role="alert">Could not refresh machines</span> : null}
          </div>
        ) : <div className="machine-picker">This computer</div>}
        <Page key={machine + route.page} machine={machine} machineName={machineName} status={status.data} statusError={status.error} reloadStatus={status.reload} param={route.param} />
      </main>
    </>
  )
}

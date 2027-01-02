// One container in full: facts, what happened, what changed, and the recovery report.

import { useState } from 'react'
import { get, post } from '../../api.js'
import { Lamp, Notice } from '../../components.jsx'
import QuickFix from '../../QuickFix.jsx'
import VersionRollback from '../../VersionRollback.jsx'
import { actionLabel, parseChange, plainText, resultLabel, splitFindings } from '../../format.js'
import { usePolling } from '../../hooks.js'
import { machineUrl } from '../../machines.js'
import { isUp } from './ContainerList.jsx'

/** Words for the recovery label: did Sentinel fix it, does a person have to, or was nothing needed. */
function recoveryOf(ticket, step) {
  if (!ticket) return { label: 'No recovery needed', tone: 'idle', text: 'No problems are recorded for this container.' }
  if (!step) return { label: 'Not recovered', tone: 'fix', text: 'No action was taken. Either monitoring is read-only, or a person has to decide.' }
  if (step.result === 'ok' || step.result === 'recovered') return { label: 'Recovered', tone: 'run', text: actionLabel(step.action) + ': ' + plainText(step.detail) }
  if (step.result === 'gave_up') return { label: 'Needs you', tone: 'fail', text: 'Sentinel did not guess a fix. ' + plainText(step.detail) }
  return { label: resultLabel(step.result), tone: 'fix', text: actionLabel(step.action) + ': ' + plainText(step.detail) }
}

function Fact({ label, value, bad, mono }) {
  return (
    <div>
      <div className="fact-label">{label}</div>
      <div className={'fact-value' + (bad ? ' bad' : '') + (mono ? ' mono' : '')}>{value}</div>
    </div>
  )
}

/** `row` is the container with its `ticket` (newest problem) and `step` (newest action), either may be null. */
export default function ContainerDetail({ row, onBack, machine = 'local', machineName = 'This computer', engine = '', canRecover = true, onChanged }) {
  const isRemote = machine !== 'local'
  const ticket = row.ticket
  // The list only has the short ticket, so the full one (with "what changed") is loaded here.
  const full = usePolling(
    () => (ticket ? get(machineUrl('/api/tickets/' + ticket.id, machine)) : Promise.resolve(null)),
    0,
    [ticket ? ticket.id : 0, machine],
  )
  const { change } = splitFindings(full.data ? full.data.ticket.findings : [])
  const changes = change ? change.details.map(parseChange) : []
  const recovery = recoveryOf(ticket, row.step)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState(null)

  async function restartRemote() {
    if (busy || !engine) return
    if (!window.confirm(`Restart "${row.name}" on "${machineName}"? This starts the stopped container and checks it for four seconds.`)) return
    setBusy(true)
    setFeedback(null)
    try {
      const response = await post('/api/remote/restart', {
        machine, name: machineName, engine, id: row.id, container: row.name,
      })
      setFeedback({ kind: 'ok', text: response.message })
    } catch (error) {
      setFeedback({ kind: 'error', text: error.message })
    } finally {
      if (onChanged) await onChanged()
      setBusy(false)
    }
  }

  return (
    <section className="section">
      <button type="button" className="btn" onClick={onBack}>&larr; All containers</button>
      <div className={'detail' + (isUp(row) ? '' : ' stopped')}>
        <div className="detail-band">
          <span>{row.name}</span>
          <Lamp tone={row.look.tone}>{row.look.lamp}</Lamp>
        </div>
        <div className="detail-body">
          <div className="form-grid">
            <Fact label="Image" value={row.image} mono />
            <Fact label="Status" value={row.status} />
            <Fact label="Exit code" value={ticket ? ticket.exit_code : row.exit_code == null ? 'None' : row.exit_code} bad={ticket != null && ticket.exit_code !== 0} />
            <Fact label="Last good run" value={row.last_good ? row.last_good.replace('T', ' ').slice(0, 16) : 'Not recorded'} />
          </div>

          <div>
            <h3>What happened</h3>
            <p>{ticket ? ticket.cause || ticket.error : 'Nothing has gone wrong with this container.'}</p>
            {ticket && ticket.oom_killed ? <p>It ran out of memory.</p> : null}
          </div>

          {changes.length > 0 ? (
            <div>
              <h3>What changed since the last good run</h3>
              <ul>
                {changes.map((item, index) => (
                  <li key={index}>{item.item === 'Change' ? item.now : item.item + ': ' + item.before + ' became ' + item.now}</li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="detail-report">
            <div className="detail-report-head">
              <h3>Recovery report</h3>
              <Lamp tone={recovery.tone}>{recovery.label}</Lamp>
            </div>
            <p>{recovery.text}</p>
            {isRemote && row.restartable && canRecover ? (
              <div style={{ marginTop: 10 }}>
                <button type="button" className="btn soft" disabled={busy || !engine} onClick={restartRemote}>
                  {busy ? 'Verifying…' : 'Restart container'}
                </button>
              </div>
            ) : null}
            {feedback ? <div style={{ marginTop: 10 }}><Notice kind={feedback.kind}>{feedback.text}</Notice></div> : null}
            {!isRemote && ticket ? <QuickFix ticket={ticket} /> : null}
            {ticket ? <a href={'#/reports/' + ticket.id} style={{ fontWeight: 600 }}>Open the full recovery report</a> : null}
            {!row.archived ? (
              <VersionRollback
                container={row.name}
                containerId={isRemote ? row.id : ''}
                machine={machine}
                machineName={machineName}
                engine={engine}
                onDone={onChanged}
              />
            ) : null}
          </div>
        </div>
      </div>
    </section>
  )
}

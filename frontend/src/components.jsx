// Small building blocks shared by the pages.

import { toneOf } from './format.js'

/** A page section with a heading and optional extra controls on the right. */
export function Section({ title, actions, children }) {
  return (
    <section className="card">
      <div className="card-head">
        <h2>{title}</h2>
        <div className="card-actions">{actions}</div>
      </div>
      {children}
    </section>
  )
}

/** A small coloured label for a state word such as "running" or "failed". */
export function Badge({ word, text }) {
  return <span className={'badge ' + toneOf(word)}>{text || word}</span>
}

/** A message line: kind is "error", "ok" or "info". Screen readers announce changes. */
export function Notice({ kind = 'info', children }) {
  if (!children) return null
  return (
    <div className={'notice ' + kind} role={kind === 'error' ? 'alert' : 'status'}>
      {children}
    </div>
  )
}

/** Text shown instead of a table when there is nothing to list. */
export function Empty({ children }) {
  return <p className="empty">{children}</p>
}

/** Shown while the first load of a page is still running. */
export function Loading() {
  return <p className="empty">Loading…</p>
}

/**
 * Shows why a page could not load. A refresh that fails later keeps the old
 * data on screen and only shows this line above it.
 */
export function LoadError({ error }) {
  if (!error) return null
  return <Notice kind="error">{error.message}</Notice>
}

/** A button that is disabled and says "Working…" while its action runs. */
export function ActionButton({ working, onClick, children, kind = '', disabled = false, title }) {
  return (
    <button className={'button ' + kind} onClick={onClick} disabled={working || disabled} title={title}>
      {working ? 'Working…' : children}
    </button>
  )
}

/** A label with an input below it, for forms. */
export function Field({ label, help, children }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {help ? <span className="field-help">{help}</span> : null}
    </label>
  )
}

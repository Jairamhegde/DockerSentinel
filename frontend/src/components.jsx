// Small building blocks shared by the pages.

import { useState } from 'react'

/** A card with a heading, optional sub line and optional controls on the right. */
export function Card({ title, sub, actions, children, id }) {
  return (
    <section className="card" id={id}>
      {title ? (
        <div className="card-head">
          <div>
            <h2>{title}</h2>
            {sub ? <p className="card-sub">{sub}</p> : null}
          </div>
          {actions ? <div className="row">{actions}</div> : null}
        </div>
      ) : null}
      {children}
    </section>
  )
}

/** A coloured status word: tone is run, fail, fix or idle. The word, not the colour, carries the meaning. */
export function Lamp({ tone, children }) {
  return <span className={'lamp ' + tone}>{children}</span>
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

/** Shows why a page could not load. A later failed refresh keeps the old data on screen. */
export function LoadError({ error }) {
  if (!error) return null
  return <Notice kind="error">{error.message}</Notice>
}

/** A button that is disabled and says "Working…" while its action runs. */
export function ActionButton({ working, onClick, children, kind = '', disabled = false, title, small = false }) {
  return (
    <button type="button" className={'btn ' + kind + (small ? ' small' : '')} onClick={onClick} disabled={working || disabled} title={title}>
      {working ? 'Working…' : children}
    </button>
  )
}

/** A label above an input, for forms. */
export function Field({ label, hint, children }) {
  return (
    <label className="field">
      <span className="label">{label}</span>
      {children}
      {hint ? <span className="hint">{hint}</span> : null}
    </label>
  )
}

/** A command in a dark box with a Copy button. */
export function CopyLine({ text }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    const worked = await copyText(text)
    setCopied(worked)
    if (worked) setTimeout(() => setCopied(false), 1500)
  }
  return (
    <div className="copyline">
      <pre className="codebox" style={{ wordBreak: 'break-all' }}>{text}</pre>
      <button type="button" className="btn" onClick={copy} style={{ minWidth: 88 }}>{copied ? 'Copied' : 'Copy'}</button>
    </div>
  )
}

/** Copy `text` to the clipboard; where the browser forbids it nothing happens (the text stays visible). */
export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch (error) {
    return false
  }
}

// The strip at the bottom of the home page that leads to the pre-deploy check.

export default function PredeployStrip() {
  return (
    <section className="section strip" aria-label="Pre-deploy check">
      <div style={{ flex: '1 1 360px' }}>
        <h2>Pre-deploy check</h2>
        <p>Check your image before deploying. Find problems now, not after it crashes.</p>
      </div>
      <a href="#/check" className="btn primary" style={{ display: 'inline-flex', alignItems: 'center', textDecoration: 'none' }}>Check my image</a>
    </section>
  )
}

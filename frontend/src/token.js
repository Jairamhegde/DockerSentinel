// The access token comes from the address "sentinel gui" prints (http://127.0.0.1:8765/#token=abc123).
// It is after "#", which browsers never send over the network; the page keeps it for this tab only.

const KEY = 'sentinel-token'

/** Read "token=..." out of a location hash such as "#token=abc&x=1". Returns '' if absent. */
export function parseTokenFromHash(hash) {
  const text = String(hash || '').replace(/^#\/?/, '')
  for (const part of text.split('&')) {
    if (part.startsWith('token=')) {
      try {
        return decodeURIComponent(part.slice('token='.length))
      } catch (error) {
        return ''
      }
    }
  }
  return ''
}

/** The hash without the token, keeping the page: "#/tickets&token=abc" -> "#/tickets". */
export function hashWithoutToken(hash) {
  const parts = String(hash || '').replace(/^#\/?/, '').split('&')
  const route = parts.find((part) => part !== '' && !part.startsWith('token='))
  return route ? '#/' + route.replace(/^\//, '') : '#/'
}

/** Called once at start-up: save a token found in the address (and remove it from the address bar), else use the saved one. */
export function captureToken(win = window) {
  const found = parseTokenFromHash(win.location.hash)
  if (found) {
    win.sessionStorage.setItem(KEY, found)
    win.history.replaceState(null, '', win.location.pathname + win.location.search + hashWithoutToken(win.location.hash))
  }
  return win.sessionStorage.getItem(KEY) || ''
}

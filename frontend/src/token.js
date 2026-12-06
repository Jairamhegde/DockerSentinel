// The access token: "sentinel gui" prints an address like
//   http://127.0.0.1:8765/#token=abc123
// The token is in the part after "#", which browsers never send over the
// network. The page keeps it for this browser tab only and hides it again.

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

/**
 * Called once at start-up. Saves a token found in the address (and removes it
 * from the address bar, keeping the page); otherwise uses the one saved
 * earlier in this tab.
 */
export function captureToken(win = window) {
  const found = parseTokenFromHash(win.location.hash)
  if (found) {
    win.sessionStorage.setItem(KEY, found)
    win.history.replaceState(null, '', win.location.pathname + win.location.search + hashWithoutToken(win.location.hash))
  }
  return win.sessionStorage.getItem(KEY) || ''
}

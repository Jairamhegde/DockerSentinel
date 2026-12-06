// Talking to the DockerSentinel server (sentinel/interface/api.py).
// Every call: sends the access token, gives up after a timeout, and turns
// every failure into an ApiError with a message that can be shown as it is.

import { captureToken } from './token.js'

const TIMEOUT_MS = 20000

let token = ''

/** Read the token once at start-up (from the address or from this tab's storage). */
export function initToken() {
  token = captureToken()
  return token
}

/** True when this tab has an access token. Without one every call would be refused. */
export function hasToken() {
  return token !== ''
}

/** An error from the server or the network. `status` is 0 when the server could not be reached. */
export class ApiError extends Error {
  constructor(status, message) {
    super(message)
    this.status = status
  }
}

/**
 * Call the API. `body` (optional) is sent as JSON. Resolves with the decoded
 * JSON answer, or throws an ApiError. `signal` lets a caller cancel the call.
 */
export async function api(method, path, body, signal) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS)
  if (signal) signal.addEventListener('abort', () => controller.abort())

  const headers = { 'X-Sentinel-Token': token }
  const options = { method, headers, signal: controller.signal, cache: 'no-store' }
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    options.body = JSON.stringify(body)
  }

  let response
  try {
    response = await fetch(path, options)
  } catch (error) {
    if (signal && signal.aborted) throw new ApiError(0, 'Cancelled')
    throw new ApiError(0, 'Cannot reach DockerSentinel. Is "sentinel gui" still running?')
  } finally {
    clearTimeout(timer)
  }

  let data = null
  try {
    data = await response.json()
  } catch (error) {
    data = null
  }

  if (!response.ok) {
    const message = data && data.error ? data.error : 'The server answered with an error (' + response.status + ').'
    throw new ApiError(response.status, message)
  }
  return data
}

/** Shortcut: GET. */
export const get = (path, signal) => api('GET', path, undefined, signal)
/** Shortcut: POST with a JSON body. */
export const post = (path, body) => api('POST', path, body === undefined ? {} : body)
/** Shortcut: PUT with a JSON body. */
export const put = (path, body) => api('PUT', path, body)
/** Shortcut: DELETE. */
export const del = (path) => api('DELETE', path)

import test from 'node:test'
import assert from 'node:assert/strict'
import { machineUrl } from './machines.js'

test('scope container and report reads while preserving limits', () => {
  assert.equal(machineUrl('/api/containers', 'local'), '/api/containers')
  assert.equal(machineUrl('/api/containers', 'lab'), '/api/containers?host=lab')
  assert.equal(machineUrl('/api/tickets?limit=100', 'a&b'), '/api/tickets?limit=100&host=a%26b')
})

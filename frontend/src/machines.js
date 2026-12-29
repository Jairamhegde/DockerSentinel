export function machineUrl(path, machine) {
  if (machine === 'local') return path
  return path + (path.includes('?') ? '&' : '?') + 'host=' + encodeURIComponent(machine)
}

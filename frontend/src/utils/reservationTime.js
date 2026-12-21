const hhmm = (value) => value.slice(0, 5)
const cruzaMedianoche = (turno) => hhmm(turno.hora_fin) < hhmm(turno.hora_inicio)

export function formatoTurno(turno) {
  return `${hhmm(turno.hora_inicio)} – ${hhmm(turno.hora_fin)}${cruzaMedianoche(turno) ? ' del día siguiente' : ''}`
}

export function inicioValido(hora, turno) {
  if (!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(hora)) return false
  const inicio = hhmm(turno.hora_inicio)
  const fin = hhmm(turno.hora_fin)
  return cruzaMedianoche(turno) ? hora >= inicio || hora < fin : hora >= inicio && hora < fin
}

export function formatoInicioEvento(hora, turno) {
  const inicio = hhmm(hora)
  const siguiente = cruzaMedianoche(turno) && inicio < hhmm(turno.hora_inicio)
  return `${inicio}${siguiente ? ' del día siguiente' : ''}`
}

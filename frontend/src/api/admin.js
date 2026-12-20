import client from './client'

// Reservas
export const adminGetReservations = (estado) =>
  client.get('/admin/reservations', { params: estado ? { estado } : {} }).then((r) => r.data)

export const adminUpdateEstado = (id, estado, extra = {}) =>
  client.patch(`/admin/reservations/${id}/estado`, { estado, ...extra }).then((r) => r.data)

export const adminExportExcel = async (estado) => {
  const params = estado ? { estado } : {}
  const res = await client.get('/admin/reservations/export', { params, responseType: 'blob' })
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = estado ? `reservas_${estado}.xlsx` : 'reservas.xlsx'
  a.click()
  URL.revokeObjectURL(url)
}

// Configuración
export const adminGetSettings = () =>
  client.get('/admin/settings').then((r) => r.data)

export const adminUpdateSetting = (key, value) =>
  client.put(`/admin/settings/${key}`, { value }).then((r) => r.data)

// Zonas
export const adminGetZones = () => client.get('/admin/zones').then((r) => r.data)

export const adminCreateZone = (data) => client.post('/admin/zones', data).then((r) => r.data)

export const adminUpdateZone = (id, data) =>
  client.put(`/admin/zones/${id}`, data).then((r) => r.data)

export const adminDeactivateZone = (id) =>
  client.delete(`/admin/zones/${id}`).then((r) => r.data)

export const adminSeed = () => client.post('/admin/seed').then((r) => r.data)

// Gastos generales
export const adminGetExpenses = () => client.get('/admin/expenses').then((r) => r.data)
export const adminCreateExpense = (data) => client.post('/admin/expenses', data).then((r) => r.data)

export const adminAddExpenseMovement = (codigo, data) =>
  client.post(`/admin/expenses/${encodeURIComponent(codigo)}/movements`, data).then((r) => r.data)

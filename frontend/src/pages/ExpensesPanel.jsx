import { useEffect, useRef, useState } from 'react'
import { adminAddExpenseMovement, adminCreateExpense, adminGetExpenses } from '../api/admin'
import { formatCurrency, formatDateShort } from '../utils/format'

const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'America/Lima' }).format()
const newForm = () => ({ concepto: '', monto: '', fecha: today() })

export default function ExpensesPanel() {
  const [form, setForm] = useState(newForm)
  const [expenses, setExpenses] = useState([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [notice, setNotice] = useState('')
  const [revision, setRevision] = useState(0)
  const [movement, setMovement] = useState(null)
  const [movementBusy, setMovementBusy] = useState(false)
  const [movementError, setMovementError] = useState('')
  const movementLock = useRef(false)
  const requestId = useRef(null)
  const submitting = useRef(false)

  useEffect(() => {
    let active = true
    setLoading(true)
    setLoadError(false)
    adminGetExpenses()
      .then((items) => { if (active) setExpenses(items) })
      .catch(() => { if (active) setLoadError(true) })
      .finally(() => { if (active) setLoading(false) })
    function startMovement(expense, tipo) {
    setMovement({ expense, tipo, fecha: today(), monto: '', referencia: '', id: crypto.randomUUID() })
    setMovementError('')
  }

  async function saveMovement(event) {
    event.preventDefault()
    if (movementLock.current) return
    const { expense, tipo, fecha, referencia, monto, id } = movement
    movementLock.current = true
    setMovementBusy(true)
    setMovementError('')
    try {
      await adminAddExpenseMovement(expense.codigo, {
        tipo, fecha, referencia: referencia.trim(), request_id: id,
        ...(tipo === 'devolucion' ? { monto } : {}),
      })
      setMovement(null)
      setNotice(tipo === 'devolucion' ? 'Devolución registrada en el saldo de Zona de Parrilla.'
        : tipo === 'anulacion' ? 'Registro anulado. Se conservó el historial.' : 'Registro marcado como préstamo.')
      setRevision((v) => v + 1)
    } catch (error) {
      const detail = error.response?.data?.detail
      setMovementError(typeof detail === 'string' ? detail : 'No se pudo confirmar el movimiento. Revisa los datos o vuelve a intentar.')
    } finally {
      movementLock.current = false
      setMovementBusy(false)
    }
  }

  const types = { prestamo: 'Marcar como préstamo', devolucion: 'Registrar devolución', anulacion: 'Anular registro' }

  return () => { active = false }
  }, [revision])

  function edit(event) {
    const { name, value } = event.target
    setForm((previous) => ({ ...previous, [name]: value }))
    setNotice('')
  }

  async function save(event) {
    event.preventDefault()
    if (submitting.current) return
    const concepto = form.concepto.trim()
    if (!concepto || !form.fecha || !/^\d+(\.\d{1,2})?$/.test(form.monto) || Number(form.monto) <= 0) {
      setSaveError('Completa el concepto, una fecha y un monto mayor a cero con hasta dos decimales.')
      return
    }
    submitting.current = true
    setSaving(true)
    setSaveError('')
    setNotice('')
    try {
      requestId.current ??= crypto.randomUUID()
      await adminCreateExpense({ ...form, concepto, request_id: requestId.current })
      requestId.current = null
      setForm(newForm())
      setNotice('Gasto registrado. Ya se toma en cuenta en el saldo y en el Excel.')
      setRevision((v) => v + 1)
    } catch (error) {
      if (error.response?.status === 409) {
        requestId.current = null
        setRevision((v) => v + 1)
        setSaveError('El intento anterior ya se registró. Revisa el historial antes de volver a guardar.')
      } else {
        setSaveError('No pude confirmar el registro. Puedes volver a intentar sin duplicar el gasto.')
      }
    } finally {
      submitting.current = false
      setSaving(false)
    }
  }

  return (
    <section className="admin-section" aria-label="Gastos generales">
      <form className="zone-form" onSubmit={save}>
        <h3>Registrar gasto</h3>
        <p>Anota un gasto general del área de parrilla. No incluyas la limpieza que ya registraste en una reserva.</p>
        <div className="zone-form-grid">
          <div className="zone-form-full field">
            <label htmlFor="expense-concept">Concepto</label>
            <input id="expense-concept" placeholder="Ej. Compra de luces navideñas" name="concepto"
              value={form.concepto} maxLength={160} onChange={edit} required disabled={saving} />
          </div>
          <div className="field">
            <label htmlFor="expense-date">Fecha del gasto</label>
            <input id="expense-date" name="fecha" type="date" value={form.fecha}
              onChange={edit} required disabled={saving} />
          </div>
          <div className="field">
            <label htmlFor="expense-amount">Monto (S/)</label>
            <input id="expense-amount" name="monto" type="number" inputMode="decimal" min="0.01"
              max="99999999.99" step="0.01" placeholder="0.00" value={form.monto}
              onChange={edit} required disabled={saving} />
          </div>
        </div>
        <div><button className="btn-primary" type="submit" disabled={saving}>
          {saving ? 'Guardando…' : 'Guardar gasto'}
        </button></div>
        {saveError && <p role="alert">{saveError}</p>}
        {notice && <p role="status">{notice}</p>}
      </form>
      <div className="admin-toolbar">
        <h3>Historial de gastos</h3>
        <button className="btn-ghost" onClick={() => setRevision((v) => v + 1)} disabled={loading}>Actualizar</button>
      </div>
      {movement && <form className="zone-form" onSubmit={saveMovement}>
        <h3>{types[movement.tipo]}: {movement.expense.concepto}</h3>
        {movement.tipo === 'anulacion' && <p>Úsalo solo si el registro fue un error. Se corrige el saldo sin borrar el historial.</p>}
        {movement.tipo === 'devolucion' && <p>Pendiente: {formatCurrency(movement.expense.pendiente)}. Registra solo dinero que ya volvió a Zona de Parrilla.</p>}
        <div className="zone-form-grid">
          <div className="field"><label htmlFor="movement-date">Fecha</label>
            <input id="movement-date" type="date" value={movement.fecha} required disabled={movementBusy}
              onChange={(e) => setMovement({ ...movement, fecha: e.target.value })} /></div>
          {movement.tipo === 'devolucion' && <div className="field"><label htmlFor="movement-amount">Monto devuelto (S/)</label>
            <input id="movement-amount" type="number" min="0.01" step="0.01" max={movement.expense.pendiente}
              value={movement.monto} required disabled={movementBusy} onChange={(e) => setMovement({ ...movement, monto: e.target.value })} /></div>}
          <div className="field zone-form-full"><label htmlFor="movement-ref">Motivo o referencia</label>
            <input id="movement-ref" value={movement.referencia} required disabled={movementBusy} maxLength={160}
              onChange={(e) => setMovement({ ...movement, referencia: e.target.value })} /></div>
        </div>
        <div className="zone-edit-actions">
          <button type="submit" className="btn-primary" disabled={movementBusy}>Confirmar</button>
          <button type="button" className="btn-ghost" onClick={() => setMovement(null)} disabled={movementBusy}>Cancelar</button>
        </div>
        {movementError && <p role="alert">{movementError}</p>}
      </form>}
      {loading && <p role="status">Cargando gastos…</p>}
      {loadError && <p role="alert">No se pudo cargar el historial. Presiona Actualizar para reintentar.</p>}
      {!loading && !loadError && (expenses.length ? (
        <div className="reservas-table-wrap">
          <table className="reservas-table">
            <thead><tr><th>Fecha</th><th>Concepto</th><th>Monto</th><th>Estado</th><th>Acciones</th></tr></thead>
            <tbody>{expenses.map((expense) => (
              <tr key={expense.codigo}>
                <td>{formatDateShort(expense.fecha) || 'Sin fecha'}</td>
                <td>{expense.concepto}</td>
                <td>{formatCurrency(expense.monto)}</td>
                <td>{expense.anulado ? 'Anulado' : expense.tipo === 'prestamo'
                  ? Number(expense.pendiente) > 0 ? `Pendiente: ${formatCurrency(expense.pendiente)}` : 'Devuelto'
                  : 'Gasto'}</td>
                <td>
                  {!expense.anulado && !movement && <>
                    {expense.tipo !== 'prestamo' && <button type="button" className="btn-ghost" onClick={() => startMovement(expense, 'prestamo')}>Marcar como préstamo</button>}
                    {expense.tipo === 'prestamo' && Number(expense.pendiente) > 0 && <button type="button" className="btn-ghost" onClick={() => startMovement(expense, 'devolucion')}>Registrar devolución</button>}
                    {Number(expense.devuelto) === 0 && <button type="button" className="btn-ghost" onClick={() => startMovement(expense, 'anulacion')}>Anular</button>}
                  </>}
                  {!!expense.movimientos?.length && <details><summary>Ver movimientos</summary><ul>
                    {expense.movimientos.map((m) => <li key={m.id}>{formatDateShort(m.fecha)}: {types[m.tipo]}
                      {Number(m.monto) > 0 ? ` (${formatCurrency(m.monto)})` : ''}. {m.referencia}</li>)}
                  </ul></details>}
                </td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      ) : <p>Todavía no hay gastos registrados.</p>)}
    </section>
  )
}

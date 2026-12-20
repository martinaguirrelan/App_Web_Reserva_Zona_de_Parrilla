import { useEffect, useRef, useState } from 'react'
import { adminCreateExpense, adminGetExpenses } from '../api/admin'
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
      {loading && <p role="status">Cargando gastos…</p>}
      {loadError && <p role="alert">No se pudo cargar el historial. Presiona Actualizar para reintentar.</p>}
      {!loading && !loadError && (expenses.length ? (
        <div className="reservas-table-wrap">
          <table className="reservas-table">
            <thead><tr><th>Fecha</th><th>Concepto</th><th>Monto</th></tr></thead>
            <tbody>{expenses.map((expense) => (
              <tr key={expense.codigo}>
                <td>{formatDateShort(expense.fecha) || 'Sin fecha'}</td>
                <td>{expense.concepto}</td>
                <td>{formatCurrency(expense.monto)}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      ) : <p>Todavía no hay gastos registrados.</p>)}
    </section>
  )
}

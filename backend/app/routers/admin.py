from uuid import UUID
from io import BytesIO
from datetime import date
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse, Response
from sqlalchemy.orm import Session
from sqlalchemy import func, text

from pydantic import BaseModel, Field, field_validator

from ..database import get_db
from ..config import settings
from ..models.reservation import Reservation
from ..models.zone import Zone
from ..models.payment import Payment
from ..models.setting import SystemSetting
from ..schemas.zone import ZoneCreate, ZoneUpdate, ZoneResponse
from ..schemas.reservation import ReservationResponse, ReservationStatusUpdate
from ..services.telegram_notifications import enqueue_payment_notice
from ..services.expense_ledger import ExpenseMovement, expense_ledger, register_movement
from .auth import get_current_admin


class SettingUpdate(BaseModel):
    value: str

router = APIRouter(prefix="/admin", tags=["admin"])

VALID_STATES = ("pendiente_pago", "en_revision", "confirmada", "rechazada", "cancelada", "pendiente_devolucion")


ESTADOS_EN_CUENTA = ("confirmada", "pendiente_devolucion")


def _neto_en_cuenta(r: Reservation) -> Decimal:
    if r.estado not in ESTADOS_EN_CUENTA:
        return Decimal("0")
    return (
        (r.monto_total or Decimal("0"))
        - (r.monto_garantia_dev or Decimal("0"))
        - (r.monto_limpieza or Decimal("0"))
    )


def _neto_reservas(db: Session) -> Decimal:
    reservas = db.query(Reservation).filter(Reservation.estado.in_(ESTADOS_EN_CUENTA))
    return sum((_neto_en_cuenta(r) for r in reservas), Decimal("0"))


def _resumen_saldo(neto_reservas: Decimal, gastos_totales: Decimal) -> dict[str, Decimal]:
    return {
        "ingresos_confirmados": neto_reservas,
        "gastos_totales": gastos_totales,
        "saldo_en_cuenta": neto_reservas - gastos_totales,
    }


def _destino_devolucion(r: Reservation) -> str:
    """Texto legible del destino de la devolución según el medio elegido."""
    if r.refund_method in ("yape", "plin"):
        return f"{r.refund_method.capitalize()}: {r.numero_celular_devolucion or '—'}"
    partes = []
    if r.banco_nombre:
        partes.append(r.banco_nombre)
    if r.cuenta_numero:
        partes.append(f"Cta {r.cuenta_numero}")
    if r.cuenta_interbancaria:
        partes.append(f"CCI {r.cuenta_interbancaria}")
    return " / ".join(partes) if partes else "—"


# ── Reservas ──────────────────────────────────────────────────────────────────

@router.get("/reservations", response_model=list[ReservationResponse])
def list_reservations(
    estado: str | None = None,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    q = db.query(Reservation)
    if estado:
        q = q.filter(Reservation.estado == estado)
    return q.order_by(Reservation.fecha.desc(), Reservation.created_at.desc(), Reservation.codigo).all()


@router.patch("/reservations/{reservation_id}/estado")
def update_estado(
    reservation_id: UUID,
    data: ReservationStatusUpdate,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    if data.estado not in VALID_STATES:
        raise HTTPException(status_code=400, detail=f"Estado inválido. Opciones: {VALID_STATES}")

    reserva = (
        db.query(Reservation)
        .filter(Reservation.id == reservation_id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if not reserva:
        raise HTTPException(status_code=404, detail="Reserva no encontrada")

    payment_confirmed = data.estado == "confirmada" and reserva.estado != "confirmada"
    reserva.estado = data.estado
    if data.notas_admin and reserva.pagos:
        reserva.pagos[-1].notas_admin = data.notas_admin
    if data.monto_garantia_dev is not None:
        reserva.monto_garantia_dev = data.monto_garantia_dev
    if data.monto_limpieza is not None:
        reserva.monto_limpieza = data.monto_limpieza

    if payment_confirmed:
        enqueue_payment_notice(db, reserva)
    db.commit()
    return {"mensaje": "Estado actualizado", "estado": data.estado}


def _get_viewable_url(stored_url: str) -> str:
    """Reescribe la URL almacenada para apuntar al bucket correcto.
    El bucket es público, por lo que la URL directa funciona sin signed URLs."""
    if not (settings.use_supabase_storage and settings.supabase_url):
        return stored_url

    bucket = settings.supabase_storage_bucket

    # Si la URL ya apunta al bucket correcto, devolverla tal cual
    if f"/object/public/{bucket}/" in stored_url:
        return stored_url

    # Si la URL apunta a un bucket distinto (ej: "vouchers" → "comprobantes"),
    # reescribir el segmento del bucket para corregirlo
    import re
    corrected = re.sub(
        r"/object/public/[^/]+/",
        f"/object/public/{bucket}/",
        stored_url,
    )
    return corrected


@router.get("/reservations/{reservation_id}/payment")
def get_payment_info(
    reservation_id: UUID,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    """Devuelve la info del comprobante de pago para ver en el panel admin."""
    reserva = db.query(Reservation).filter(Reservation.id == reservation_id).first()
    if not reserva:
        raise HTTPException(status_code=404, detail="Reserva no encontrada")
    if not reserva.pagos:
        raise HTTPException(status_code=404, detail="Sin comprobante cargado.")
    pago = reserva.pagos[-1]
    return {
        "archivo_url": _get_viewable_url(pago.archivo_url),
        "archivo_nombre": pago.archivo_nombre,
        "notas_admin": pago.notas_admin,
        "created_at": pago.created_at,
    }


# ── Stats ─────────────────────────────────────────────────────────────────────

@router.get("/stats")
def get_stats(
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    """Dashboard: totales, ingresos y distribución por estado y zona."""
    total = db.query(func.count(Reservation.id)).scalar() or 0

    por_estado = (
        db.query(Reservation.estado, func.count(Reservation.id))
        .group_by(Reservation.estado)
        .all()
    )

    gastos_totales = sum((g["salida_neta"] for g in expense_ledger(db)), Decimal("0"))
    saldo = _resumen_saldo(_neto_reservas(db), gastos_totales)

    ingresos_totales = (
        db.query(func.sum(Reservation.monto_total))
        .filter(Reservation.estado.in_(("pendiente_pago", "en_revision", "confirmada")))
        .scalar()
        or Decimal("0")
    )

    por_zona = (
        db.query(Zone.nombre, func.count(Reservation.id))
        .join(Reservation, Reservation.zone_id == Zone.id)
        .filter(Reservation.estado.in_(("pendiente_pago", "en_revision", "confirmada")))
        .group_by(Zone.nombre)
        .all()
    )

    # Reservas de los últimos 30 días
    from datetime import datetime, timedelta
    hace_30 = datetime.utcnow() - timedelta(days=30)
    recientes = (
        db.query(func.count(Reservation.id))
        .filter(Reservation.created_at >= hace_30)
        .scalar()
        or 0
    )

    return {
        "total_reservas": total,
        "reservas_recientes_30d": recientes,
        **{clave: float(valor) for clave, valor in saldo.items()},
        "ingresos_proyectados": float(ingresos_totales),
        "por_estado": {e: c for e, c in por_estado},
        "por_zona": {z: c for z, c in por_zona},
    }


class ExpenseCreate(BaseModel):
    request_id: UUID
    concepto: str = Field(min_length=1, max_length=160)
    monto: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    fecha: date

    @field_validator("concepto", mode="before")
    @classmethod
    def strip_concept(cls, value):
        return value.strip() if isinstance(value, str) else value


class ExpenseResponse(BaseModel):
    codigo: str
    concepto: str
    monto: Decimal
    fecha: date | None


@router.get("/expenses")
def list_expenses(db: Session = Depends(get_db), _: str = Depends(get_current_admin)):
    return expense_ledger(db)


@router.post("/expenses/{codigo}/movements", status_code=204)
def add_expense_movement(codigo: str, data: ExpenseMovement, db: Session = Depends(get_db),
                         admin: str = Depends(get_current_admin)):
    register_movement(db, codigo, data, admin)
    return Response(status_code=204)


@router.post("/expenses", response_model=ExpenseResponse, status_code=201)
def create_expense(
    data: ExpenseCreate, db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    params = {"codigo": f"G-{data.request_id.hex}", "concepto": data.concepto,
              "fecha": data.fecha, "monto": data.monto}
    existing = db.execute(text(
        "INSERT INTO public.gastos (codigo, concepto, fecha, monto) "
        "VALUES (:codigo, :concepto, :fecha, :monto) "
        "ON CONFLICT (codigo) DO NOTHING "
        "RETURNING codigo, concepto, fecha, monto"
    ), params).mappings().one_or_none()
    if existing is None:
        existing = db.execute(text(
            "SELECT codigo, concepto, fecha, monto FROM public.gastos WHERE codigo = :codigo"
        ), {"codigo": params["codigo"]}).mappings().one()
        saved = ExpenseResponse.model_validate(dict(existing))
        if any(getattr(saved, key) != params[key] for key in ("concepto", "fecha", "monto")):
            raise HTTPException(409, "El gasto ya se guardó con otros datos. Actualiza el listado.")
    db.commit()
    return existing


# ── Exportar Excel ────────────────────────────────────────────────────────────
@router.get("/reservations/export")
def export_excel(
    estado: str | None = None,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    """Exporta las reservas y el saldo general con el detalle de gastos."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment

    q = db.query(Reservation)
    if estado:
        q = q.filter(Reservation.estado == estado)
    reservas = q.order_by(Reservation.created_at.desc()).all()

    wb = Workbook()
    ws = wb.active
    ws.title = "Reservas"

    header_fill = PatternFill("solid", fgColor="D97706")
    header_font = Font(bold=True, color="FFFFFF")

    headers = [
        "Código", "Residente", "Departamento", "Email",
        "Zona", "Fecha", "Hora inicio", "Hora fin",
        "Monto total (S/.)", "Estado",
        "Garantía devuelta (S/.)", "Cargo limpieza (S/.)",
        "Refund residente (S/.)", "Neto en cuenta (S/.)",
        "Medio devolución", "Destino devolución",
        "Notas", "Fecha creación", "Mes", "Año",
    ]
    ws.append(headers)
    for col, _ in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    ESTADO_LABELS = {
        "pendiente_pago": "Pendiente de Pago",
        "en_revision": "En Revisión",
        "confirmada": "Pago Confirmado",
        "rechazada": "Rechazado",
        "cancelada": "Cancelada",
        "pendiente_devolucion": "Terminado",
    }
    REFUND_LABELS = {"banco": "Transferencia", "plin": "Plin", "yape": "Yape"}

    for r in reservas:
        es_terminada = r.estado == "pendiente_devolucion"
        garantia = float(r.monto_garantia_dev) if r.monto_garantia_dev is not None else None
        limpieza = float(r.monto_limpieza) if r.monto_limpieza is not None else None
        # El residente recibe la garantía completa; la limpieza es gasto de la cuenta.
        refund_residente = garantia if es_terminada and garantia is not None else None
        ws.append([
            r.codigo,
            r.usuario.nombre if r.usuario else "",
            r.usuario.departamento if r.usuario else "",
            r.usuario.email if r.usuario else "",
            r.zona.nombre if r.zona else "",
            r.fecha.strftime("%d/%m/%Y") if r.fecha else "",
            r.hora_inicio.strftime("%H:%M") if r.hora_inicio else "",
            r.hora_fin.strftime("%H:%M") if r.hora_fin else "",
            float(r.monto_total),
            ESTADO_LABELS.get(r.estado, r.estado),
            garantia if garantia is not None else "",
            limpieza if limpieza is not None else "",
            refund_residente if refund_residente is not None else "",
            float(_neto_en_cuenta(r)),
            REFUND_LABELS.get(r.refund_method, "") if es_terminada else "",
            _destino_devolucion(r) if es_terminada else "",
            r.notas or "",
            r.created_at.strftime("%d/%m/%Y %H:%M") if r.created_at else "",
            r.fecha.month if r.fecha else None,
            r.fecha.year if r.fecha else None,
        ])

    for col in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 40)

    gastos = expense_ledger(db)
    gastos_totales = sum((gasto["salida_neta"] for gasto in gastos), Decimal("0"))
    # El saldo general conserva el mismo alcance que el panel, incluso con filtro.
    neto_reservas = _neto_reservas(db) if estado else sum(
        (_neto_en_cuenta(r) for r in reservas), Decimal("0")
    )
    saldo = _resumen_saldo(neto_reservas, gastos_totales)
    hoja_gastos = wb.create_sheet("Gastos")
    hoja_gastos.append(["Resumen general", None, None, "Monto (S/.)"])
    hoja_gastos.append(["Neto de reservas", None, None, saldo["ingresos_confirmados"]])
    hoja_gastos.append(["Salidas netas (gastos y préstamos)", None, None, saldo["gastos_totales"]])
    hoja_gastos.append(["Saldo después de gastos", None, None, saldo["saldo_en_cuenta"]])
    hoja_gastos.append([])
    hoja_gastos.append(["Código", "Concepto", "Fecha", "Monto (S/.)", "Tipo", "Estado",
                        "Devuelto (S/.)", "Pendiente (S/.)", "Salida neta (S/.)"])
    for gasto in gastos:
        estado_gasto = ("Anulado" if gasto["anulado"] else
                        ("Pendiente" if gasto["pendiente"] else "Devuelto") if gasto["tipo"] == "prestamo" else "Registrado")
        hoja_gastos.append([gasto["codigo"], gasto["concepto"], gasto["fecha"], Decimal(str(gasto["monto"])),
                            "Préstamo" if gasto["tipo"] == "prestamo" else "Gasto", estado_gasto,
                            gasto["devuelto"], gasto["pendiente"], gasto["salida_neta"]])
        for column in (1, 2):
            hoja_gastos.cell(hoja_gastos.max_row, column).data_type = "s"
        hoja_gastos.cell(hoja_gastos.max_row, 3).number_format = "dd/mm/yyyy"
    if any(g["movimientos"] for g in gastos):
        history = wb.create_sheet("Movimientos gastos")
        history.append(["Gasto origen", "Movimiento", "Fecha", "Monto (S/.)", "Referencia"])
        labels = {"prestamo": "Clasificación como préstamo", "anulacion": "Anulación", "devolucion": "Devolución"}
        for gasto in gastos:
            for movement in gasto["movimientos"]:
                history.append([gasto["codigo"], labels[movement["tipo"]], movement["fecha"],
                                Decimal(str(movement["monto"])), movement["referencia"]])
                for column in (1, 5):
                    history.cell(history.max_row, column).data_type = "s"
                history.cell(history.max_row, 3).number_format = "dd/mm/yyyy"
                history.cell(history.max_row, 4).number_format = "#,##0.00"
        for cell in history[1]:
            cell.font = header_font
            cell.fill = header_fill
        for column, width in {"A": 40, "B": 32, "C": 16, "D": 18, "E": 52}.items():
            history.column_dimensions[column].width = width
        history.freeze_panes = "A2"
    for fila in (1, 6):
        for cell in hoja_gastos[fila]:
            cell.fill = header_fill
            cell.font = header_font
    hoja_gastos["A4"].font = Font(bold=True)
    hoja_gastos["D4"].font = Font(bold=True)
    for column in ("D", "G", "H", "I"):
        for cell in hoja_gastos[column]:
            if cell.data_type == "n" and cell.value is not None:
                cell.number_format = "#,##0.00"
    for columna, ancho in {"A": 38, "B": 44, "C": 16, "D": 18, "E": 16, "F": 16, "G": 18, "H": 18, "I": 18}.items():
        hoja_gastos.column_dimensions[columna].width = ancho
    hoja_gastos.freeze_panes = "A7"
    hoja_gastos.auto_filter.ref = f"A6:I{hoja_gastos.max_row}"

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    filename = f"reservas{'_' + estado if estado else ''}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ── Zonas ─────────────────────────────────────────────────────────────────────

@router.get("/zones", response_model=list[ZoneResponse])
def list_all_zones(
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    return db.query(Zone).order_by(Zone.created_at).all()


@router.post("/zones", response_model=ZoneResponse, status_code=201)
def create_zone(
    data: ZoneCreate,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    zone = Zone(**data.model_dump())
    db.add(zone)
    db.commit()
    db.refresh(zone)
    return zone


@router.put("/zones/{zone_id}", response_model=ZoneResponse)
def update_zone(
    zone_id: UUID,
    data: ZoneUpdate,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    zone = db.query(Zone).filter(Zone.id == zone_id).first()
    if not zone:
        raise HTTPException(status_code=404, detail="Zona no encontrada")
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(zone, field, value)
    db.commit()
    db.refresh(zone)
    return zone


@router.delete("/zones/{zone_id}", status_code=204)
def deactivate_zone(
    zone_id: UUID,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    zone = db.query(Zone).filter(Zone.id == zone_id).first()
    if not zone:
        raise HTTPException(status_code=404, detail="Zona no encontrada")
    zone.activa = False
    db.commit()


# ── Seed ──────────────────────────────────────────────────────────────────────

@router.post("/seed", status_code=201)
def seed_zones(
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    if db.query(Zone).count() > 0:
        raise HTTPException(status_code=400, detail="Ya existen zonas configuradas.")

    defaults = [
        Zone(
            nombre="Zona Parrilla Simple",
            descripcion="Parrilla cubierta para hasta 10 personas. Incluye carbón y utensilios básicos.",
            precio_base=150,
        ),
        Zone(
            nombre="Zona Parrilla + SUM Bar",
            descripcion="Parrilla completa con acceso al SUM y barra. Ideal para eventos grandes.",
            precio_base=280,
        ),
    ]
    db.add_all(defaults)
    db.commit()
    return {"mensaje": f"{len(defaults)} zonas creadas correctamente."}


# ── Configuración / Settings ──────────────────────────────────────────────────

@router.get("/settings")
def list_settings(
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    rows = db.query(SystemSetting).all()
    return {r.key: r.value for r in rows}


@router.put("/settings/{key}")
def update_setting(
    key: str,
    data: SettingUpdate,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    setting = db.query(SystemSetting).filter(SystemSetting.key == key).first()
    if not setting:
        raise HTTPException(status_code=404, detail="Configuración no encontrada")
    setting.value = data.value
    db.commit()
    return {"key": key, "value": setting.value}

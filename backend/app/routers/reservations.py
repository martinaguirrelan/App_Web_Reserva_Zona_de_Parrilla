from uuid import UUID
from datetime import date, time
import re
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..database import get_db
from ..models.reservation import Reservation
from ..models.zone import Zone
from ..models.user import User
from ..schemas.reservation import ReservationCreate, ReservationResponse
from ..services.telegram_notifications import enqueue_reservation_notice
from ..services.reservation_service import (
    check_date_availability,
    get_available_slots,
    get_monthly_availability,
    generate_codigo,
    horario_turno,
    hora_dentro_del_turno,
)

router = APIRouter(prefix="/reservations", tags=["reservations"])


@router.get("/availability")
def slot_availability(
    zone_id: UUID,
    fecha: date = Query(...),
    db: Session = Depends(get_db),
):
    return get_available_slots(db, zone_id, fecha)


@router.get("/calendar")
def monthly_calendar(
    zone_id: UUID,
    year: int = Query(..., ge=2024, le=2100),
    month: int = Query(..., ge=1, le=12),
    db: Session = Depends(get_db),
):
    return get_monthly_availability(db, zone_id, year, month)


@router.post("/", response_model=ReservationResponse, status_code=201)
def create_reservation(data: ReservationCreate, db: Session = Depends(get_db)):
    hora_inicio, hora_fin = horario_turno(data.fecha)
    # Older forms can omit this field; reject before creating any user or reservation.
    if not data.hora_inicio_evento:
        raise HTTPException(
            422,
            "Indica la hora de inicio del evento. Si el campo no aparece, recarga la página y vuelve al formulario.",
        )
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", data.hora_inicio_evento):
        raise HTTPException(422, "Indica la hora de inicio del evento en formato HH:MM.")
    hora_inicio_evento = time.fromisoformat(data.hora_inicio_evento)
    if not hora_dentro_del_turno(hora_inicio_evento, hora_inicio, hora_fin):
        raise HTTPException(
            422,
            f"El evento debe empezar desde las {hora_inicio:%H:%M} y antes de las {hora_fin:%H:%M} del día siguiente (hora de Lima).",
        )

    zone = db.query(Zone).filter(Zone.id == data.zone_id, Zone.activa == True).first()
    if not zone:
        raise HTTPException(status_code=404, detail="Zona no encontrada o inactiva")

    # Validación CA2 + CA3: un solo turno diario, bloqueo global de fecha
    if not check_date_availability(db, data.fecha):
        raise HTTPException(
            status_code=409,
            detail="La fecha seleccionada ya está reservada. El espacio solo permite una reserva diaria.",
        )

    user = User(nombre=data.nombre, departamento=data.departamento, email=data.email)
    db.add(user)
    db.flush()

    codigo = generate_codigo(db)
    reserva = Reservation(
        codigo=codigo,
        user_id=user.id,
        zone_id=data.zone_id,
        fecha=data.fecha,
        banco_nombre=data.banco_nombre,
        cuenta_numero=data.cuenta_numero,
        refund_method=data.refund_method,
        cuenta_interbancaria=data.cuenta_interbancaria,
        numero_celular_devolucion=data.numero_celular_devolucion,
        hora_inicio=hora_inicio,
        hora_fin=hora_fin,
        hora_inicio_evento=hora_inicio_evento,
        monto_total=zone.precio_base,
        notas=data.notas,
    )
    db.add(reserva)

    try:
        enqueue_reservation_notice(db, reserva)
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="La fecha ya fue reservada por otra persona al mismo tiempo. Elegí otra fecha.",
        )

    db.refresh(reserva)
    return reserva


@router.get("/{codigo}", response_model=ReservationResponse)
def get_reservation(codigo: str, db: Session = Depends(get_db)):
    reserva = db.query(Reservation).filter(Reservation.codigo == codigo.upper()).first()
    if not reserva:
        raise HTTPException(status_code=404, detail="Reserva no encontrada")
    return reserva

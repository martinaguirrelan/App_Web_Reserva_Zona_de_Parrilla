"""Cola persistente de avisos. Nunca hace I/O con Telegram durante el POST."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import re
from threading import Event, Thread
from uuid import UUID, uuid4

import requests
from sqlalchemy import DDL, DateTime, ForeignKey, String, Uuid, event, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from ..config import settings
from ..database import Base, SessionLocal
from ..models.reservation import Reservation

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
DEPARTMENT_CODE = re.compile(r"(?:[A-Za-z]{1,3}[- ]?)?[0-9]{1,5}(?:[- ]?[A-Za-z]{1,3})?")


def utc_now() -> datetime:
    # La base existente usa timestamps UTC sin zona.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class NoticeDeliveryFields:
    state: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    due_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, index=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime)


class TelegramNotice(NoticeDeliveryFields, Base):
    __tablename__ = "reservation_telegram_outbox"

    reservation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("reservas.id", ondelete="CASCADE"), primary_key=True
    )


class TelegramPaymentNotice(NoticeDeliveryFields, Base):
    __tablename__ = "reservation_telegram_payment_outbox"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    reservation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("reservas.id", ondelete="CASCADE"), index=True
    )


for notice_table in (TelegramNotice.__table__, TelegramPaymentNotice.__table__):
    event.listen(
        notice_table,
        "after_create",
        DDL("ALTER TABLE %(fullname)s ENABLE ROW LEVEL SECURITY")
        .execute_if(dialect="postgresql"),
    )


def configured() -> bool:
    return (
        settings.telegram_notifications_enabled
        and bool(re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", settings.telegram_bot_token.get_secret_value()))
        and bool(re.fullmatch(r"[1-9][0-9]*", settings.telegram_chat_id))
    )


def enqueue_reservation_notice(db: Session, reservation: Reservation) -> None:
    if configured():
        db.flush()
        db.add(TelegramNotice(reservation_id=reservation.id))


def enqueue_payment_notice(db: Session, reservation: Reservation) -> None:
    if configured():
        db.add(TelegramPaymentNotice(reservation_id=reservation.id))


@dataclass(frozen=True)
class Delivery:
    state: str
    retry_after: int = 0


def send_telegram(token: str, chat_id: str, message: str) -> Delivery:
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message},
            timeout=(3, 6),
            allow_redirects=False,
        )
    except requests.exceptions.ConnectTimeout:
        return Delivery("pending")
    except requests.exceptions.RequestException:
        # Telegram no ofrece idempotencia para sendMessage. Un timeout de
        # lectura puede ocultar una entrega: no repetir a ciegas.
        return Delivery("uncertain")

    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    if response.status_code == 429:
        params = payload.get("parameters")
        hint = params.get("retry_after") if isinstance(params, dict) else None
        return Delivery("pending", hint if type(hint) is int and hint > 0 else 30)
    if response.ok and payload.get("ok") is True:
        return Delivery("sent")
    if 400 <= response.status_code < 500:
        return Delivery("failed")
    return Delivery("uncertain")


def notice_text(reservation: Reservation, *, payment_confirmed: bool = False) -> str:
    department = (reservation.usuario.departamento or "").strip() if reservation.usuario else ""
    # La entrada es libre: limita el aviso a un código de departamento, nunca texto arbitrario.
    label = department if DEPARTMENT_CODE.fullmatch(department) else "no identificado"
    title = "Pago confirmado en Zona de Parrilla" if payment_confirmed else "Nueva reserva de Zona de Parrilla"
    status = "Estado: pago confirmado" if payment_confirmed else "Estado al registrarse: pendiente de pago"
    event_start = reservation.hora_inicio_evento
    overnight = reservation.hora_fin < reservation.hora_inicio
    end_suffix = " del día siguiente" if overnight else ""
    event_suffix = " del día siguiente" if overnight and event_start is not None and event_start < reservation.hora_inicio else ""
    event_line = f"Inicio del evento: {event_start:%H:%M}{event_suffix} (Lima)\n" if event_start is not None else ""
    return (
        f"{title}\n"
        f"Fecha: {reservation.fecha:%d/%m/%Y}\n"
        f"Turno: {reservation.hora_inicio:%H:%M}–{reservation.hora_fin:%H:%M}{end_suffix} (Lima)\n"
        f"{event_line}"
        f"Departamento: {label}\n"
        f"{status}"
    )


def _notice_key(model):
    return model.id if model is TelegramPaymentNotice else model.reservation_id


def _claim_one(model=TelegramNotice):
    now = utc_now()
    with SessionLocal.begin() as db:
        stale = db.execute(
            update(model)
            .where(
                model.state == "sending",
                model.claimed_at < now - timedelta(minutes=2),
            )
            .values(state="uncertain")
        ).rowcount
        if stale:
            logger.warning("Telegram: %s entrega(s) sin confirmación; no se reenviarán automáticamente", stale)
        notice = db.scalars(
            select(model)
            .where(model.state == "pending", model.due_at <= now)
            .order_by(model.due_at, _notice_key(model))
            .with_for_update(skip_locked=True)
            .limit(1)
        ).first()
        if notice is None:
            return None
        reservation = db.get(Reservation, notice.reservation_id)
        if reservation is None:
            notice.state = "failed"
            return None
        notice.state = "sending"
        notice.attempts += 1
        notice.claimed_at = now
        payment = model is TelegramPaymentNotice
        notice_id = notice.id if payment else notice.reservation_id
        return notice_id, notice.attempts, notice_text(reservation, payment_confirmed=payment)


def _deliver_one(model=TelegramNotice) -> bool:
    claimed = _claim_one(model)
    if claimed is None:
        return False
    notice_id, attempt, message = claimed
    delivery = send_telegram(
        settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id, message
    )
    state = delivery.state
    if state == "pending" and attempt >= MAX_ATTEMPTS:
        state = "failed"
    now = utc_now()
    with SessionLocal.begin() as db:
        db.execute(
            update(model)
            .where(
                _notice_key(model) == notice_id,
                model.state == "sending",
                model.attempts == attempt,
            )
            .values(
                state=state,
                due_at=now + timedelta(seconds=max(delivery.retry_after, 15 * 2 ** attempt)),
                claimed_at=None,
                delivered_at=now if state == "sent" else None,
            )
        )
    if state in ("failed", "uncertain"):
        logger.warning("Telegram: aviso %s para una reserva (intento %s)", state, attempt)
    return True


def start_telegram_worker() -> Event | None:
    if not configured():
        if settings.telegram_notifications_enabled:
            logger.warning("Telegram: configuración incompleta; avisos desactivados")
        return None

    stop = Event()

    def run() -> None:
        while not stop.is_set():
            try:
                for _ in range(5):
                    if stop.is_set():
                        break
                    created = _deliver_one()
                    confirmed = _deliver_one(TelegramPaymentNotice)
                    if not (created or confirmed):
                        break
            except Exception:
                # No volcar excepciones HTTP ni URLs que podrían incluir el token.
                logger.warning("Telegram: no se pudo procesar la cola de avisos")
            stop.wait(5)

    Thread(target=run, name="reservation-telegram-notices", daemon=True).start()
    return stop

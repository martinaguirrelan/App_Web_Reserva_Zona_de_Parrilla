from datetime import date, time, timedelta
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///./unused-telegram-test.db")

import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import get_db
from app.models import Reservation, User, Zone
from app.routers.reservations import router
from app.routers.admin import router as admin_router
from app.routers.auth import get_current_admin
from app.services import telegram_notifications as notices


class TelegramDeliveryTests(unittest.TestCase):
    def test_uses_only_minimal_payload(self):
        response = Mock(status_code=200, ok=True)
        response.json.return_value = {"ok": True}
        with patch.object(notices.requests, "post", return_value=response) as post:
            text = notices.notice_text(Reservation(
                fecha=date(2026, 12, 10), hora_inicio=time(9), hora_fin=time(22),
                notas="private", codigo="private-code",
                usuario=User(nombre="private-name", departamento="3B", email="private@example.org"),
            ))
            self.assertEqual(notices.send_telegram("123:fake", "1", text).state, "sent")
        self.assertIn("10/12/2026", text)
        self.assertIn("09:00–22:00", text)
        self.assertIn("Departamento: 3B", text)
        self.assertNotIn("private", text)
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        self.assertEqual(set(post.call_args.kwargs["json"]), {"chat_id", "text"})

    def test_department_only_accepts_unit_codes(self):
        reservation = Reservation(fecha=date(2026, 12, 10), hora_inicio=time(9), hora_fin=time(22))
        self.assertIn("Departamento: no identificado", notices.notice_text(reservation))
        for value, expected in [
            (" 301 ", "301"), ("A-302", "A-302"), ("PH 3", "PH 3"), ("3B", "3B"),
            ("", "no identificado"), ("999888777", "no identificado"),
            ("A@ejemplo.pe", "no identificado"), ("3B\nComentario", "no identificado"),
        ]:
            with self.subTest(value=value):
                reservation.usuario = User(nombre="fixture", departamento=value)
                message = notices.notice_text(reservation)
                self.assertEqual(message.splitlines()[3], f"Departamento: {expected}")
                self.assertEqual(len(message.splitlines()), 5)

    def test_rate_limit_honors_retry_after(self):
        response = Mock(status_code=429, ok=False)
        response.json.return_value = {"parameters": {"retry_after": 90}}
        with patch.object(notices.requests, "post", return_value=response):
            self.assertEqual(notices.send_telegram("123:fake", "1", ""), notices.Delivery("pending", 90))

    def test_no_retry_on_ambiguous_read_timeout(self):
        with patch.object(notices.requests, "post", side_effect=requests.exceptions.ReadTimeout):
            self.assertEqual(notices.send_telegram("123:fake", "1", "").state, "uncertain")
        with patch.object(notices.requests, "post", side_effect=requests.exceptions.ConnectTimeout):
            self.assertEqual(notices.send_telegram("123:fake", "1", "").state, "pending")

    def test_rejects_permanent_failure(self):
        response = Mock(status_code=403, ok=False)
        response.json.return_value = {"ok": False}
        with patch.object(notices.requests, "post", return_value=response):
            self.assertEqual(notices.send_telegram("123:fake", "1", "").state, "failed")


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = create_engine(f"sqlite:///{self.tmp.name}/test.db")
        self.addCleanup(self.engine.dispose)
        notices.Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        worker_sessions = patch.object(notices, "SessionLocal", self.sessions)
        worker_sessions.start()
        self.addCleanup(worker_sessions.stop)

    def seed(self, db, enabled):
        user = User(nombre="synthetic-name", departamento="301", email="synthetic@example.org")
        zone = Zone(nombre="test", precio_base=1)
        db.add_all((user, zone))
        db.flush()
        reservation = Reservation(
            codigo="TEST", user_id=user.id, zone_id=zone.id,
            fecha=date(2026, 12, 10), hora_inicio=time(9), hora_fin=time(22), monto_total=1,
        )
        db.add(reservation)
        with patch.object(notices, "configured", return_value=enabled):
            notices.enqueue_reservation_notice(db, reservation)
        db.flush()
        return reservation.id

    def test_reservation_endpoint_persists_notice_without_calling_telegram(self):
        with self.sessions.begin() as db:
            zone = Zone(nombre="fixture", precio_base=1)
            db.add(zone)
            db.flush()
            zone_id = str(zone.id)

        app = FastAPI()
        app.include_router(router, prefix="/api")

        def isolated_db():
            with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = isolated_db
        with TestClient(app) as client, patch.object(
            notices, "configured", return_value=True
        ), patch.object(notices.requests, "post") as telegram:
            payload = {
                "nombre": "Fixture", "departamento": "301", "zone_id": zone_id,
                "fecha": "2027-01-10", "turno": "dia",
            }
            for without_time in (payload, {**payload, "hora_inicio_evento": None}):
                response = client.post("/api/reservations/", json=without_time)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertIn("recarga la página", response.json()["detail"])
            with self.sessions() as db:
                self.assertIsNone(db.scalars(select(Reservation)).first())
                self.assertIsNone(db.scalars(select(User)).first())
                self.assertIsNone(db.scalars(select(notices.TelegramNotice)).first())
            for invalid in ("", "08:59", "00:00", "00:59", "9:00", "14:30:02", "14:30Z"):
                with self.subTest(invalid=invalid):
                    response = client.post("/api/reservations/", json={**payload, "hora_inicio_evento": invalid})
                    self.assertEqual(response.status_code, 422, response.text)
            response = client.post("/api/reservations/", json={**payload, "hora_inicio_evento": "14:30"})
            self.assertEqual(response.status_code, 201, response.text)
            data = response.json()
            self.assertEqual(data["estado"], "pendiente_pago")
            self.assertEqual(data["hora_inicio_evento"], "14:30:00")
            self.assertEqual((data["hora_inicio"], data["hora_fin"]), ("09:00:00", "00:00:00"))
            detail = client.get(f"/api/reservations/{data['codigo']}")
            self.assertEqual(detail.json()["hora_inicio_evento"], "14:30:00")
            duplicate = client.post("/api/reservations/", json={**payload, "hora_inicio_evento": "18:00"})
            self.assertEqual(duplicate.status_code, 409)
            telegram.assert_not_called()
        with self.sessions() as db:
            self.assertEqual(db.scalars(select(notices.TelegramNotice)).one().state, "pending")
            reservation = db.scalars(select(Reservation)).one()
            self.assertEqual(reservation.hora_inicio_evento, time(14, 30))
            for confirmed in (False, True):
                message = notices.notice_text(reservation, payment_confirmed=confirmed)
                self.assertIn("Turno: 09:00–00:00 del día siguiente (Lima)", message)
                self.assertIn("Inicio del evento: 14:30 (Lima)", message)

    def test_disabled_still_creates_a_reservation(self):
        with self.sessions.begin() as db:
            ident = self.seed(db, False)
        with self.sessions() as db:
            self.assertIsNotNone(db.get(Reservation, ident))
            self.assertIsNone(db.get(notices.TelegramNotice, ident))

    def test_enqueue_rolls_back_with_reservation(self):
        with self.sessions() as db:
            ident = self.seed(db, True)
            self.assertIsNotNone(db.get(notices.TelegramNotice, ident))
            db.rollback()
        with self.sessions() as db:
            self.assertIsNone(db.get(Reservation, ident))
            self.assertIsNone(db.get(notices.TelegramNotice, ident))

    def test_worker_retries_and_does_not_resend_success(self):
        with self.sessions.begin() as db:
            ident = self.seed(db, True)
        with patch.object(notices, "send_telegram", side_effect=[
            notices.Delivery("pending", 120), notices.Delivery("sent"),
        ]) as send:
            self.assertTrue(notices._deliver_one())
            self.assertFalse(notices._deliver_one())
            with self.sessions.begin() as db:
                notice = db.get(notices.TelegramNotice, ident)
                self.assertEqual(notice.attempts, 1)
                self.assertGreater(notice.due_at, notices.utc_now())
                notice.due_at = notices.utc_now() - timedelta(seconds=1)
            self.assertTrue(notices._deliver_one())
            self.assertFalse(notices._deliver_one())
            self.assertEqual(send.call_count, 2)
            self.assertIn("Departamento: 301", send.call_args.args[2])
            self.assertNotIn("synthetic", send.call_args.args[2])
        with self.sessions() as db:
            self.assertEqual(db.get(notices.TelegramNotice, ident).state, "sent")
            self.assertEqual(len(db.scalars(select(notices.TelegramNotice)).all()), 1)

    def test_restarted_worker_does_not_blindly_resend(self):
        with self.sessions.begin() as db:
            ident = self.seed(db, True)
        self.assertIsNotNone(notices._claim_one())
        with self.sessions.begin() as db:
            db.get(notices.TelegramNotice, ident).claimed_at = notices.utc_now() - timedelta(minutes=3)
        self.assertIsNone(notices._claim_one())
        with self.sessions() as db:
            self.assertEqual(db.get(notices.TelegramNotice, ident).state, "uncertain")


    def admin_app(self, authenticated=True):
        app = FastAPI()
        app.include_router(admin_router, prefix="/api")

        def isolated_db():
            with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = isolated_db
        if authenticated:
            app.dependency_overrides[get_current_admin] = lambda: "test-admin"
        return app

    def test_payment_notice_only_for_effective_confirmation(self):
        with self.sessions.begin() as db:
            ident = self.seed(db, True)
        path = f"/api/admin/reservations/{ident}/estado"
        with TestClient(self.admin_app()) as client, patch.object(
            notices, "configured", return_value=True
        ), patch.object(notices.requests, "post") as telegram:
            # Subir un comprobante deja "en revisión"; no equivale a confirmar.
            for state, expected in [("en_revision", 0), ("confirmada", 1),
                                    ("confirmada", 1), ("cancelada", 1),
                                    ("confirmada", 2)]:
                response = client.patch(path, json={"estado": state})
                self.assertEqual(response.status_code, 200, response.text)
                with self.sessions() as db:
                    rows = db.scalars(select(notices.TelegramPaymentNotice)).all()
                    self.assertEqual(len(rows), expected)
                    self.assertTrue(all(row.reservation_id == ident for row in rows))
                    self.assertEqual(len(db.scalars(select(notices.TelegramNotice)).all()), 1)
            telegram.assert_not_called()

    def test_payment_notice_delivery_omits_financial_and_contact_data(self):
        with self.sessions.begin() as db:
            ident = self.seed(db, False)
            reservation = db.get(Reservation, ident)
            reservation.banco_nombre = "private-bank"
            reservation.cuenta_numero = "private-account"
            reservation.estado = "confirmada"
            with patch.object(notices, "configured", return_value=True):
                notices.enqueue_payment_notice(db, reservation)
        with patch.object(notices, "send_telegram", return_value=notices.Delivery("sent")) as send:
            self.assertFalse(notices._deliver_one())
            self.assertTrue(notices._deliver_one(notices.TelegramPaymentNotice))
            self.assertFalse(notices._deliver_one(notices.TelegramPaymentNotice))
            send.assert_called_once()
            message = send.call_args.args[2]
        self.assertIn("Pago confirmado en Zona de Parrilla", message)
        self.assertIn("Departamento: 301", message)
        self.assertIn("Estado: pago confirmado", message)
        for value in ("private-bank", "private-account", "synthetic", "TEST", "pendiente de pago"):
            self.assertNotIn(value, message)
        with self.sessions() as db:
            self.assertEqual(db.scalars(select(notices.TelegramPaymentNotice)).one().state, "sent")

    def test_payment_notice_rollback_also_reverts_status(self):
        with self.sessions.begin() as db:
            ident = self.seed(db, False)
        with self.sessions() as db, patch.object(notices, "configured", return_value=True):
            reservation = db.get(Reservation, ident)
            reservation.estado = "confirmada"
            notices.enqueue_payment_notice(db, reservation)
            db.flush()
            db.rollback()
        with self.sessions() as db:
            self.assertEqual(db.get(Reservation, ident).estado, "pendiente_pago")
            self.assertFalse(db.scalars(select(notices.TelegramPaymentNotice)).all())

    def test_payment_notice_requires_admin(self):
        with self.sessions.begin() as db:
            ident = self.seed(db, False)
        with TestClient(self.admin_app(authenticated=False)) as client:
            response = client.patch(f"/api/admin/reservations/{ident}/estado", json={"estado": "confirmada"})
        self.assertEqual(response.status_code, 401)
        with self.sessions() as db:
            self.assertEqual(db.get(Reservation, ident).estado, "pendiente_pago")
            self.assertFalse(db.scalars(select(notices.TelegramPaymentNotice)).all())

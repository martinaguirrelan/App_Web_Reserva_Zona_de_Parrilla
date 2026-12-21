from datetime import date, time
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///./unused-overnight-test.db")

from fastapi import HTTPException
from app.routers.reservations import create_reservation
from app.schemas.reservation import ReservationCreate
from app.services.reservation_service import horario_turno, hora_dentro_del_turno, get_available_slots
from app.services.telegram_notifications import notice_text


class OvernightScheduleTests(unittest.TestCase):
    def test_day_of_booking_controls_closing_and_keeps_availability(self):
        for day in range(4, 11):  # 4 = Monday; 8 = Friday; 9 = Saturday.
            with self.subTest(day=day), patch(
                "app.services.reservation_service.check_date_availability", return_value=False
            ) as available:
                fecha = date(2027, 1, day)
                end = time(1 if day in (8, 9) else 0)
                self.assertEqual(horario_turno(fecha), (time(9), end))
                slot, = get_available_slots(None, uuid4(), fecha)
                self.assertEqual(slot["hora_fin"], end.strftime("%H:%M"))
                self.assertIn("del día siguiente", slot["label"])
                self.assertFalse(slot["disponible"])
                available.assert_called_once_with(None, fecha)

    def test_hour_boundaries(self):
        for hour, weekday, weekend in [
            (time(9), True, True), (time(22), True, True), (time(23, 59), True, True),
            (time(0), False, True), (time(0, 59), False, True), (time(1), False, False),
            (time(8, 59), False, False),
        ]:
            with self.subTest(hour=hour):
                self.assertEqual(hora_dentro_del_turno(hour, *horario_turno(date(2027, 1, 10))), weekday)
                self.assertEqual(hora_dentro_del_turno(hour, *horario_turno(date(2027, 1, 8))), weekend)

    def test_friday_rejects_exact_closing_before_database_access(self):
        data = ReservationCreate(nombre="Prueba", departamento="301", zone_id=uuid4(),
                                 fecha="2027-01-08", turno="dia", hora_inicio_evento="01:00")
        with self.assertRaises(HTTPException) as caught:
            create_reservation(data, db=None)
        self.assertEqual(caught.exception.status_code, 422)
        self.assertIn("01:00 del día siguiente", caught.exception.detail)

    def test_notice_distinguishes_event_after_midnight_and_historical_turns(self):
        reservation = SimpleNamespace(usuario=None, fecha=date(2027, 1, 8),
                                      hora_inicio=time(9), hora_fin=time(1), hora_inicio_evento=time(0, 30))
        self.assertIn("Inicio del evento: 00:30 del día siguiente (Lima)", notice_text(reservation))
        self.assertIn("Turno: 09:00–01:00 del día siguiente (Lima)", notice_text(reservation))
        reservation.hora_fin = time(22)
        reservation.hora_inicio_evento = time(16)
        self.assertNotIn("del día siguiente", notice_text(reservation))

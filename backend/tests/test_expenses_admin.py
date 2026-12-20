from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import sqlite3
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from test_reservation_export import reservation
from app.database import get_db
from app.routers.admin import router
from app.routers.auth import get_current_admin
from unittest.mock import MagicMock


class AdminExpensesTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        db_path = Path(directory) / "expenses.db"
        sqlite3.register_adapter(Decimal, str)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)

        @event.listens_for(self.engine, "connect")
        def attach_public(connection, _):
            connection.execute("ATTACH DATABASE ? AS public", (str(db_path),))

        with self.engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE public.gastos (codigo TEXT PRIMARY KEY, concepto TEXT NOT NULL, "
                "fecha DATE, monto NUMERIC NOT NULL CHECK (monto > 0))"
            ))
        app = FastAPI()
        app.include_router(router, prefix="/api")
        def db():
            with Session(self.engine) as session:
                yield session
        app.dependency_overrides[get_db] = db
        app.dependency_overrides[get_current_admin] = lambda: "fixture-admin"
        self.app = app
        self.client = self.enterContext(TestClient(app))
        self.url = "/api/admin/expenses"
        self.payload = {"request_id": str(uuid4()), "concepto": " Compra de luces navideñas ",
                        "fecha": "2026-12-19", "monto": "82.50"}

    def test_create_list_and_safe_retry(self):
        first = self.client.post(self.url, json=self.payload)
        second = self.client.post(self.url, json=self.payload)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.json(), first.json())
        result = self.client.get(self.url).json()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["concepto"], "Compra de luces navideñas")
        self.assertEqual(result[0]["fecha"], "2026-12-19")
        self.assertEqual(Decimal(result[0]["monto"]), Decimal("82.50"))

    def test_same_request_with_different_fields_does_not_overwrite(self):
        self.assertEqual(self.client.post(self.url, json=self.payload).status_code, 201)
        self.assertEqual(self.client.post(
            self.url, json={**self.payload, "monto": "1.00"}
        ).status_code, 409)
        self.assertEqual(Decimal(self.client.get(self.url).json()[0]["monto"]), Decimal("82.50"))

    def test_bad_inputs_do_not_create_expenses(self):
        for data in [{"monto": 0}, {"monto": "-1"}, {"monto": "0.001"}, {"monto": "100000000"},
                     {"concepto": "  "}, {"fecha": "2026-02-30"}]:
            with self.subTest(data=data):
                self.assertEqual(self.client.post(self.url, json={**self.payload, **data}).status_code, 422)
        self.assertEqual(self.client.get(self.url).json(), [])

    def test_require_admin_for_read_and_write(self):
        self.app.dependency_overrides.pop(get_current_admin)
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.assertEqual(self.client.post(self.url, json=self.payload).status_code, 401)

    def test_registered_expense_is_in_excel_and_changes_balance(self):
        self.assertEqual(self.client.post(self.url, json=self.payload).status_code, 201)
        with self.engine.connect() as connection:
            rows = [
                {**row, "fecha": date.fromisoformat(row["fecha"]), "monto": Decimal(str(row["monto"]))}
                for row in connection.execute(text("SELECT * FROM public.gastos")).mappings()
            ]
        # Use the same persisted rows to exercise the real export endpoint's scope and math.
        report_db = MagicMock()
        report_db.query.return_value.order_by.return_value.all.return_value = [
            reservation("FIXTURE", date(2026, 12, 19)),
        ]
        report_db.execute.return_value.mappings.return_value.all.return_value = rows
        self.app.dependency_overrides[get_db] = lambda: report_db
        resp = self.client.get("/api/admin/reservations/export")
        sheet = load_workbook(BytesIO(resp.content))["Gastos"]
        self.assertEqual(sheet["D2"].value, 100)
        self.assertEqual(sheet["D3"].value, 82.5)
        self.assertEqual(sheet["D4"].value, 17.5)
        self.assertEqual(sheet["B7"].value, "Compra de luces navideñas")

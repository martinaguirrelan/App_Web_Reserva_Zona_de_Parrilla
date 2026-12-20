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

        @event.listens_for(self.engine, "before_cursor_execute", retval=True)
        def sqlite_without_row_lock(conn, cursor, stmt, params, context, many):
            return stmt.removesuffix(" FOR UPDATE"), params

        with self.engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE public.gastos (codigo TEXT PRIMARY KEY, concepto TEXT NOT NULL, "
                "fecha DATE, monto NUMERIC NOT NULL CHECK (monto > 0))"
            ))
            connection.execute(text(
                "CREATE TABLE public.movimientos_gastos (id TEXT PRIMARY KEY, gasto_codigo TEXT NOT NULL, "
                "tipo TEXT NOT NULL, fecha DATE NOT NULL, monto NUMERIC NOT NULL, referencia TEXT NOT NULL, "
                "creado_por TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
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
        self.assertEqual(self.client.post(self.url + "/G-unknown/movements", json={}).status_code, 401)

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
        report_db.execute.return_value.mappings.return_value.all.side_effect = [rows, []]
        self.app.dependency_overrides[get_db] = lambda: report_db
        resp = self.client.get("/api/admin/reservations/export")
        sheet = load_workbook(BytesIO(resp.content))["Gastos"]
        self.assertEqual(sheet["D2"].value, 100)
        self.assertEqual(sheet["D3"].value, 82.5)
        self.assertEqual(sheet["D4"].value, 17.5)
        self.assertEqual(sheet["B7"].value, "Compra de luces navideñas")

    def movement(self, codigo, tipo, **extra):
        return self.client.post(self.url + f"/{codigo}/movements", json={
            "request_id": str(uuid4()), "tipo": tipo, "fecha": "2026-12-20",
            "referencia": "Prueba ficticia", **extra,
        })

    def test_loan_partial_return_full_return_and_retries(self):
        code = self.client.post(self.url, json={**self.payload, "monto": "100"}).json()["codigo"]
        self.assertEqual(self.movement(code, "devolucion", monto="40").status_code, 409)
        self.assertEqual(self.movement(code, "prestamo").status_code, 204)
        retry = str(uuid4())
        self.assertEqual(self.movement(code, "devolucion", monto="40", request_id=retry).status_code, 204)
        self.assertEqual(self.movement(code, "devolucion", monto="40", request_id=retry).status_code, 204)
        self.assertEqual(self.movement(code, "devolucion", monto="39", request_id=retry).status_code, 409)
        self.assertEqual(self.movement(code, "devolucion", monto="61").status_code, 409)
        self.assertEqual(self.movement(code, "anulacion").status_code, 409)
        row = self.client.get(self.url).json()[0]
        self.assertEqual((row["monto"], row["devuelto"], row["pendiente"], row["salida_neta"]), (100, 40, 60, 60))
        self.assertEqual(len(row["movimientos"]), 2)
        self.assertEqual(self.movement(code, "devolucion", monto="60").status_code, 204)
        row = self.client.get(self.url).json()[0]
        self.assertEqual((row["devuelto"], row["pendiente"], row["salida_neta"]), (100, 0, 0))

    def test_void_leaves_original_and_requires_reason(self):
        code = self.client.post(self.url, json=self.payload).json()["codigo"]
        self.assertEqual(self.movement(code, "anulacion", referencia=" ").status_code, 422)
        self.assertEqual(self.movement(code, "anulacion", fecha="2026-12-18").status_code, 422)
        self.assertEqual(self.movement(code, "anulacion").status_code, 204)
        self.assertEqual(self.movement(code, "anulacion").status_code, 409)
        row = self.client.get(self.url).json()[0]
        self.assertEqual(row["monto"], 82.5)
        self.assertTrue(row["anulado"])
        self.assertEqual(row["salida_neta"], 0)
        self.assertEqual(row["movimientos"][0]["monto"], 82.5)

    def test_export_keeps_original_shows_audit_and_restores_balance(self):
        code = self.client.post(self.url, json={**self.payload, "monto": "100"}).json()["codigo"]
        self.assertEqual(self.movement(code, "prestamo").status_code, 204)
        self.assertEqual(self.movement(code, "devolucion", monto="40", referencia="=ficticio").status_code, 204)
        with self.engine.connect() as connection:
            expenses = connection.execute(text("SELECT * FROM public.gastos")).mappings().all()
            movements = connection.execute(text("SELECT * FROM public.movimientos_gastos ORDER BY monto")).mappings().all()
        report_db = MagicMock()
        report_db.query.return_value.order_by.return_value.all.return_value = [
            reservation("FIXTURE", date(2026, 12, 19)),
        ]
        report_db.execute.return_value.mappings.return_value.all.side_effect = [expenses, movements]
        self.app.dependency_overrides[get_db] = lambda: report_db
        report = self.client.get("/api/admin/reservations/export")
        workbook = load_workbook(BytesIO(report.content))
        result = workbook["Gastos"]
        self.assertEqual((result["D3"].value, result["D4"].value), (60, 40))
        self.assertEqual((result["D7"].value, result["G7"].value, result["H7"].value), (100, 40, 60))
        history = workbook["Movimientos gastos"]
        self.assertEqual(history["B3"].value, "Devolución")
        self.assertEqual(history["E3"].data_type, "s")

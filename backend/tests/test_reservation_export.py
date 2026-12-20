from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

os.environ.setdefault("DATABASE_URL", "sqlite:///./unused-export-test.db")

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.database import get_db
from app.routers.admin import router
from app.routers.auth import get_current_admin


def reservation(code, reserved_date):
    return SimpleNamespace(
        codigo=code, fecha=reserved_date, created_at=datetime(2025, 11, 20, 14),
        usuario=None, zona=None, hora_inicio=None, hora_fin=None,
        estado="confirmada", monto_total=Decimal("100"), monto_garantia_dev=None,
        monto_limpieza=None, refund_method=None, notas=None,
    )


class ReservationExportTests(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.query = self.db.query.return_value
        self.db.execute.return_value.mappings.return_value.all.return_value = []
        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_current_admin] = lambda: "fixture-admin"
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def download(self, filename="reservas.xlsx", **params):
        response = self.client.get("/api/admin/reservations/export", params=params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-disposition"], f'attachment; filename="{filename}"')
        self.assertEqual(response.headers["content-type"],
                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        return load_workbook(BytesIO(response.content))

    def test_exports_numeric_month_and_year_of_reservation_without_shifting_columns(self):
        self.query.order_by.return_value.all.return_value = [
            reservation("DIC", date(2026, 12, 31)),
            reservation("ENE", date(2027, 1, 1)),
            reservation("SIN", None),
        ]
        workbook = self.download()
        self.assertEqual(workbook.sheetnames, ["Reservas", "Gastos"])
        sheet = workbook["Reservas"]
        self.assertEqual([sheet.cell(1, c).value for c in (6, 18, 19, 20)],
                         ["Fecha", "Fecha creación", "Mes", "Año"])
        self.assertEqual([sheet.cell(2, c).value for c in (6, 18, 19, 20)],
                         ["31/12/2026", "20/11/2025 14:00", 12, 2026])
        self.assertEqual([sheet.cell(3, c).value for c in (6, 19, 20)],
                         ["01/01/2027", 1, 2027])
        self.assertEqual([sheet.cell(4, c).value for c in (19, 20)], [None, None])
        self.assertEqual([sheet.cell(3, c).data_type for c in (19, 20)], ["n", "n"])
        self.assertEqual(workbook["Gastos"]["D4"].value, 300)

    def test_empty_filtered_download_keeps_headers_and_summary(self):
        self.query.filter.return_value.order_by.return_value.all.return_value = []
        self.query.filter.return_value.__iter__.return_value = iter([
            reservation("DIC", date(2026, 12, 31)),
        ])
        workbook = self.download(filename="reservas_cancelada.xlsx", estado="cancelada")
        self.assertEqual(workbook["Reservas"].max_row, 1)
        self.assertEqual([workbook["Reservas"].cell(1, c).value for c in (19, 20)],
                         ["Mes", "Año"])
        self.assertEqual(workbook["Gastos"]["D4"].value, 100)
        self.query.filter.return_value.order_by.assert_called_once()

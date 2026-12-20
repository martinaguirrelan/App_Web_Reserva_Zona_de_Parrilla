from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text


class ExpenseMovement(BaseModel):
    request_id: UUID
    tipo: Literal["prestamo", "devolucion", "anulacion"]
    fecha: date
    referencia: str = Field(min_length=1, max_length=160)
    monto: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)

    @field_validator("referencia", mode="before")
    @classmethod
    def strip_reference(cls, value):
        return value.strip() if isinstance(value, str) else value


def dec(value):
    return Decimal(str(value))


def expense_ledger(db):
    expenses = db.execute(text(
        "SELECT codigo, concepto, fecha, monto FROM public.gastos ORDER BY fecha DESC NULLS LAST, codigo"
    )).mappings().all()
    movements = db.execute(text(
        "SELECT id, gasto_codigo, tipo, fecha, monto, referencia "
        "FROM public.movimientos_gastos ORDER BY created_at, id"
    )).mappings().all()
    by_code = {}
    for move in movements:
        by_code.setdefault(move["gasto_codigo"], []).append(dict(move))
    return [summarize_expense(dict(row), by_code.get(row["codigo"], [])) for row in expenses]


def summarize_expense(row, moves):
    original = dec(row["monto"])
    loan = any(m["tipo"] == "prestamo" for m in moves)
    void = any(m["tipo"] == "anulacion" for m in moves)
    returned = sum((dec(m["monto"]) for m in moves if m["tipo"] == "devolucion"), Decimal("0"))
    row.update(tipo="prestamo" if loan else "gasto", anulado=void, devuelto=returned,
               pendiente=original-returned if loan and not void else Decimal("0"),
               salida_neta=Decimal("0") if void else original-returned, movimientos=moves)
    return row


def register_movement(db, codigo, data, admin):
    # Lock the original expense to serialize validation and writes on the same principal.
    row = db.execute(text(
        "SELECT codigo, fecha, monto FROM public.gastos WHERE codigo=:codigo FOR UPDATE"
    ), {"codigo": codigo}).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Gasto no encontrado.")
    original = dec(row["monto"])
    amount = data.monto if data.tipo == "devolucion" else original if data.tipo == "anulacion" else Decimal("0")
    if (data.tipo == "devolucion") != (data.monto is not None):
        raise HTTPException(422, "Indica un monto solo para una devolución.")
    prior = db.execute(text(
        "SELECT gasto_codigo, tipo, fecha, monto, referencia FROM public.movimientos_gastos WHERE id=:id"
    ), {"id": str(data.request_id)}).mappings().one_or_none()
    if prior:
        expected = (codigo, data.tipo, data.fecha.isoformat(), amount, data.referencia)
        got = (prior["gasto_codigo"], prior["tipo"], str(prior["fecha"]), dec(prior["monto"]), prior["referencia"])
        if got != expected:
            raise HTTPException(409, "Este intento ya se guardó con otros datos.")
        return
    if row["fecha"] and data.fecha.isoformat() < str(row["fecha"]):
        raise HTTPException(422, "La fecha del movimiento no puede ser anterior al gasto.")
    moves = db.execute(text(
        "SELECT tipo, monto FROM public.movimientos_gastos WHERE gasto_codigo=:codigo"
    ), {"codigo": codigo}).mappings().all()
    current = summarize_expense(dict(row), [dict(m) for m in moves])
    if current["anulado"]:
        raise HTTPException(409, "Este registro ya está anulado.")
    if data.tipo == "prestamo" and current["tipo"] == "prestamo":
        raise HTTPException(409, "Este registro ya está marcado como préstamo.")
    if data.tipo == "anulacion" and current["devuelto"] > 0:
        raise HTTPException(409, "El préstamo tiene devoluciones. No se puede anular como si nunca hubiera existido.")
    if data.tipo == "devolucion" and (current["tipo"] != "prestamo" or amount > current["pendiente"]):
        raise HTTPException(409, "La devolución debe corresponder a un préstamo y no superar su monto pendiente.")
    written = db.execute(text(
        "INSERT INTO public.movimientos_gastos (id, gasto_codigo, tipo, fecha, monto, referencia, creado_por) "
        "VALUES (:id, :codigo, :tipo, :fecha, :monto, :referencia, :admin) ON CONFLICT (id) DO NOTHING RETURNING id"
    ), {"id": str(data.request_id), "codigo": codigo, "tipo": data.tipo, "fecha": data.fecha,
        "monto": amount, "referencia": data.referencia, "admin": admin}).scalar_one_or_none()
    if written is None:
        raise HTTPException(409, "Este identificador ya está en uso. Actualiza el listado.")
    db.commit()

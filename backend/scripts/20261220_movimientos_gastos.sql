BEGIN;
CREATE TABLE IF NOT EXISTS public.movimientos_gastos (
  id text PRIMARY KEY,
  gasto_codigo text NOT NULL REFERENCES public.gastos(codigo) ON DELETE RESTRICT,
  tipo text NOT NULL CHECK (tipo IN ('prestamo', 'devolucion', 'anulacion')),
  fecha date NOT NULL,
  monto numeric(10,2) NOT NULL,
  referencia text NOT NULL CHECK (length(btrim(referencia)) BETWEEN 1 AND 160),
  creado_por text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((tipo = 'prestamo' AND monto = 0) OR (tipo <> 'prestamo' AND monto > 0))
);
CREATE INDEX IF NOT EXISTS movimientos_gastos_por_gasto ON public.movimientos_gastos (gasto_codigo);
CREATE UNIQUE INDEX IF NOT EXISTS movimientos_gastos_unicos
  ON public.movimientos_gastos (gasto_codigo, tipo) WHERE tipo IN ('prestamo', 'anulacion');
ALTER TABLE public.movimientos_gastos ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.movimientos_gastos FROM PUBLIC, anon, authenticated;
COMMIT;

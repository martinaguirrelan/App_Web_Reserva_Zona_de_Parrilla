# Movimientos de gastos y préstamos

Registrar la salida primero. Para un préstamo al edificio, abrir Gastos y usar «Marcar como préstamo» en su fila. La clasificación no cambia el saldo. Solo cuando el dinero efectivamente vuelve a Zona de Parrilla, registrar una devolución parcial o total, con fecha y referencia. El saldo aumenta en ese importe y el préstamo mantiene su principal original y el historial.

«Anular» queda para registros erróneos. Exige motivo, revierte lógicamente el gasto y deja evidencia. No se puede anular un préstamo que ya tiene devoluciones ni registrar importes que excedan el saldo pendiente. Las devoluciones y anulaciones no realizan ninguna transferencia. Los registros anteriores no cambian de tipo automáticamente.

## Publicación

1. Antes de fusionar, ejecutar la migración aditiva `backend/scripts/20261220_movimientos_gastos.sql` en el proyecto de producción autorizado. No modifica ni borra filas de `gastos`.
2. Confirmar que el rol del backend tenga las operaciones necesarias sobre la tabla nueva, manteniendo inhabilitado el acceso directo de `anon` y `authenticated`. No conceder acceso al navegador.
3. Desplegar la API y el panel. Verificar salud y las rutas protegidas sin registrar transacciones ficticias en producción. Probar movimientos con datos ficticios en un entorno aislado.
4. Si se necesita volver al código anterior, no eliminar la tabla ni sus movimientos. El código anterior omite los créditos de la tabla nueva; evitar operar así sin conciliar el saldo.

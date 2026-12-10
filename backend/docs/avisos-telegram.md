# Avisos de reservas por Telegram

El envío está desactivado por defecto. Las reservas hechas antes de activar la función no generan avisos retroactivos. Cada alta posterior almacena la reserva y un aviso pendiente en una transacción. El servidor envía fuera del flujo de reserva, a un único chat privado. El mensaje contiene solo fecha, turno, código de departamento y estado inicial. Si el campo no tiene un formato de departamento válido, se muestra «no identificado». No se envían nombres, contactos, notas ni datos de pago.

La confirmación administrativa del pago genera un segundo aviso privado: «Pago confirmado en Zona de Parrilla». Solo un cambio efectivo al estado Pago confirmado crea el evento, en la misma transacción que guarda ese estado. Cargar un comprobante, repetir el mismo estado o cambiar a otros estados no genera ese aviso. El evento no incluye importes, medios, comprobantes ni datos bancarios. No se envían confirmaciones históricas de manera retroactiva.

## Activación

1. Crear un bot de uso exclusivo para este aviso con @BotFather. Abrir su chat desde la cuenta destinataria y tocar Iniciar. No añadirlo a grupos.
2. Verificar de forma segura el ID del chat privado de esa cuenta (el nombre de usuario del bot no es el ID). No incluir el token en una URL del navegador, historial, tickets, repositorio ni mensajes.
3. En el servicio **backend** de Render configurar `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` como variables de entorno; activar con `TELEGRAM_NOTIFICATIONS_ENABLED=true`. No requiere cambios en Vercel.
4. Probar con una reserva identificada como prueba, sin pago, y verificar que el mensaje llega al chat correcto y no contiene datos del residente. Liberar el turno. Mantener el aviso de respaldo hasta completar esa prueba.

## Entrega y recuperación

La cola permanece en PostgreSQL al reiniciar. El proceso reserva cada mensaje con un bloqueo de fila. Los límites de frecuencia y el tiempo de espera al conectar se reintentan con límite; errores definitivos quedan en `failed`. Si la entrega pudo haberse realizado pero no hubo confirmación, queda en `uncertain` y no se reenvía automáticamente: comprobar el chat antes de cualquier recuperación manual. Los errores no incluyen el token ni los datos del residente. Un servicio suspendido no procesa avisos hasta volver a iniciar.

Para pausar sin afectar reservas, cambiar `TELEGRAM_NOTIFICATIONS_ENABLED` a `false`. Para ejecutar las pruebas locales, desde `backend`: `python -m unittest discover -s tests -v`. Las pruebas simulan Telegram y no contactan cuentas reales.

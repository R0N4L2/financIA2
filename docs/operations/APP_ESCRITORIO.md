# App de escritorio

`ABRIR_APP.bat` → `pythonw -m financia2.desktop`. Ventana nativa con [pywebview](https://pywebview.flowrl.com/)
(extra `app`) sobre WebView2, incluido en Windows 11. La página se carga en memoria: no hay servidor, puertos ni
recursos de Internet. En Linux o macOS pywebview necesita su propio motor gráfico y no se ha probado.

## Carteras

| Tipo | De dónde sale | Total |
|---|---|---|
| Anotada a mano | Lo que escribe el usuario: activo, cantidad y precio medio en USD. Sin claves ni conexión | Mis carteras |
| Simulador | `trading.paper_orders` y `paper_balances` | Simulador |
| Broker de práctica | Alpaca paper o exchange en testnet, solo si ya hay claves en `.env` | Simulador |

- Ganancia = valor actual − capital aportado. En los simuladores usa coste medio con comisiones incluidas.
- Lo anotado y lo simulado nunca se suman entre sí.
- Si falta el precio o el coste de un activo, la ganancia se muestra como «—», nunca como cero.
- USD, USDT y USDC se valoran 1:1. No hay conversión de otras monedas.
- La curva guarda un punto por día desde el primer uso (`portfolio.daily_pnl`); no reconstruye días anteriores.
- En una cartera anotada, cambiar cantidades cambia la ganancia desde ese día; no registra ventas ya cerradas.
- «Quitar» oculta la cartera; sus datos siguen en DuckDB (`portfolio.wallets.archived`).

La primera vez se añaden las tablas `portfolio.*` (migración `0004_desktop_wallets`). Si la base ya existía, antes se
copia a `data/runtime/financia2.antes-app-<fecha>.duckdb`.

## Ejecución automática

Un ciclo descarga velas, calcula señales, consulta al jurado, opera en el simulador si está activado y actualiza
precios. Con la app abierta se ejecuta al tocar (cada 6 h por defecto) y refresca precios cada 15 minutos.

- **Con la app cerrada:** el interruptor crea la tarea «FinancIA2 automatico» en el Programador de tareas, solo para el
  usuario actual y sin administrador. Despierta cada hora, pero trabaja solo si toca. Necesita el equipo encendido y la
  sesión iniciada. Apagar el interruptor la elimina.
- **Operar solo en el simulador** (apagado por defecto): compra señales `VALIDADA` con tamaño mayor que cero y vende
  cuando la señal pasa a `VENDER` o `NO OPERAR`. Cada orden pasa por `ops/gate.py`. Nunca envía órdenes a un broker,
  ni siquiera de práctica.
- **Acciones y ETF:** sin claves de Alpaca, Yahoo no da precio de compra y venta, y el control de riesgo rechaza la
  orden. En la práctica, el simulador automático solo opera cripto.

Ajustes en `data/runtime/app_ajustes.json`, último resultado en `app_ultima_ejecucion.json` y errores en `logs/app.log`.

## Telegram en el celular (solo para ver)

`desktop/telegram.py`. El usuario crea su propio bot con @BotFather y escribe la clave en la app, que la comprueba y la
guarda en `.env` (`TELEGRAM_BOT_TOKEN`). Después muestra un código de 8 dígitos, válido 15 minutos y 10 intentos; el
chat privado que lo escribe queda vinculado (`TELEGRAM_CHAT_ID`). Los demás chats no reciben respuesta.

- **Botones:** Resumen, Señales, Carteras y Dashboard completo (un archivo HTML sin red ni JavaScript).
- **Avisos:** un resumen tras cada análisis. Suena solo si cambió alguna señal; si el análisis falla, avisa una vez.
- **No opera:** los mensajes se comparan con una lista fija de consultas. No hay órdenes, pausas ni ajustes por Telegram.
- **Cuándo contesta:** al momento con la app abierta. Cerrada, en menos de una hora si está activo «También con la app
  cerrada». Con el computador apagado no contesta; Telegram guarda los mensajes pendientes hasta 24 horas.
- **Privacidad:** señales e importes pasan por los servidores de Telegram, y los chats con bots no tienen cifrado de
  extremo a extremo. «Mostrar mis carteras en Telegram» permite excluir las carteras anotadas a mano.
- **Sin puertos:** el equipo consulta `api.telegram.org`; nada entra desde Internet.
- «Desconectar» borra la clave y el chat de `.env`. Para anular la clave del todo, usa `/revoke` en @BotFather.

Con Telegram conectado también llegan los avisos de cada orden simulada (`agent_trading.alerts`).
Estado sin la clave en `data/runtime/telegram.json`.

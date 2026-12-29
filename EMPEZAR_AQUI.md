# Empezar aquí — no necesitas conocimientos técnicos

FinancIA2 está preparado para que Claude Code haga la instalación y las tareas técnicas por ti.

## Primera instalación

### Opción A: doble clic (sin Claude Code)

1. Descomprime la carpeta `FinancIA2` donde quieras (por ejemplo, en Documentos).
2. Haz doble clic en **`INSTALAR_FINANCIA2.bat`**.
3. Si Python no está instalado, te preguntará si autorizas instalar Python 3.11 solo para tu usuario. Responde `S` y Enter.
4. Espera el mensaje **"Instalación completada en modo paper"**. Si algo falla, usa la opción B y pide: “Repara la instalación de FinancIA2”.

No necesita administrador, no borra datos y puedes ejecutarlo de nuevo cuantas veces quieras.

### Opción B: con Claude Code

1. Abre la carpeta `FinancIA2` en Claude Code.
2. Escribe: **Instala FinancIA2 en este computador. Haz todo lo que puedas de forma autónoma y pídeme autorización solo para acciones sensibles.**
3. Claude Code revisará el computador y realizará la instalación. Cuando necesite permiso, te explicará qué va a hacer y por qué.
4. Al finalizar, Claude Code te dirá qué quedó funcionando y qué necesita una decisión tuya.

No necesitas abrir PowerShell, instalar Python manualmente, activar entornos, editar archivos ni copiar mensajes de error.

### Opcional: contenedores (Kiri o Docker)

Para empezar, usa la opción A o B de arriba: el instalador de doble clic sigue siendo el camino recomendado. Existe una forma alternativa con contenedores (Kiri o Docker), pensada para configuraciones más técnicas; no la necesitas. Si te interesa, pídele a Claude Code que te la explique: te pedirá permiso antes de instalar nada. Detalles en [`docs/operations/CONTENEDORES.md`](docs/operations/CONTENEDORES.md).

## Abrir la app

Haz doble clic en **`ABRIR_APP.bat`**. Se abre una ventana con cuatro pestañas:

- **Resumen:** cuánto ganan o pierden tus carteras y el simulador, y las señales de ahora.
- **Señales:** el detalle de cada señal y lo que votó el jurado.
- **Carteras:** cada cartera por separado. Agrega las tuyas escribiendo qué tienes; no se piden claves.
- **Automático:** cada cuánto se actualiza, si también lo hace con la app cerrada y si el simulador opera solo.

Todo es simulado: la app no puede enviar órdenes reales. Más detalles en [`docs/operations/APP_ESCRITORIO.md`](docs/operations/APP_ESCRITORIO.md).

### Verla en el celular con Telegram

En la app, abre **Automático** y pulsa **Conectar** en «Ver en el celular con Telegram». La app te guía: creas un bot
gratuito con @BotFather, escribes su clave en la app y mandas un código desde tu celular. Es solo para ver, y el
computador tiene que estar encendido.

## Ver el dashboard

Haz doble clic en **`ABRIR_DASHBOARD.bat`**. Actualiza las señales con datos públicos de mercado y abre el panel en tu navegador. Es un archivo local: no abre puertos ni envía datos a ningún lado.

## Qué puede hacer por ti

Puedes escribirle normalmente:

- “Comprueba que todo esté funcionando”.
- “Actualiza el sistema sin perder mis datos”.
- “Prepara el análisis de BTC y SPY”.
- “Ejecuta un backtest en modo simulado”.
- “Explícame los riesgos de esta estrategia”.
- “Repara el problema y comprueba que quedó resuelto”.

## Permisos

Claude Code puede necesitar tu autorización para instalar software del sistema, descargar modelos grandes, usar servicios externos que puedan tener coste, cambiar configuraciones fuera de la carpeta o habilitar integraciones. Lee cada autorización antes de aprobarla.

**Trading real permanece deshabilitado.** La instalación inicial funciona en modo paper, sin enviar órdenes a un broker real.

## Requisito previo

Claude Code debe estar instalado y abierto. Es la herramienta que realiza el trabajo técnico; FinancIA2 no puede iniciar Claude Code si todavía no existe en el computador.

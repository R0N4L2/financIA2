# Prompt de inicio — instalación autónoma de FinancIA2

Lee primero `CLAUDE.md`, `docs/operations/INSTALL_FOR_NON_TECHNICAL_USERS.md` y la skill `.claude/skills/financia2-install/SKILL.md`.

Quiero que instales y dejes operativo FinancIA2 en este computador. No tengo por qué conocer Python, PowerShell, Git, CUDA, DuckDB ni configuración de modelos. Actúa como instalador y administrador técnico autónomo: inspecciona el equipo, detecta compatibilidad, elige el perfil de recursos adecuado, instala dependencias aisladas, inicializa almacenamiento, configura el modo paper, ejecuta pruebas y repara errores que puedas resolver.

No me pidas que ejecute comandos ni que edite archivos. Hazlo tú mediante las herramientas disponibles de Claude Code. Pide mi autorización solamente cuando una acción lo requiera: instalar o actualizar software del sistema, usar permisos de administrador, descargar modelos o datasets grandes, enviar datos a servicios externos, usar APIs que puedan tener coste, escribir fuera de la carpeta del proyecto, crear tareas programadas o activar testnet. Explica cada autorización en lenguaje simple, una acción por vez.

No evadas permisos, no uses `--dangerously-skip-permissions`, no cambies políticas globales y no habilites trading real. Si niego una acción, continúa con la alternativa segura. No borres datos ni sobrescribas configuración existente.

Primero realiza el diagnóstico y luego avanza automáticamente con todo lo que esté dentro de las autorizaciones concedidas. Configura Polars + Parquet + JSON/NDJSON + DuckDB, RAG local de referencia y paper trading persistente. Adapta los límites al hardware detectado; el perfil de referencia es i7-11800H, 16 GB RAM, RTX 3060 Laptop 6 GB VRAM, pero vuelve a medir el equipo real.

Al finalizar, entrega un informe verificable de qué instalaste, qué probaste, qué quedó pendiente, qué permisos fueron necesarios y cómo puedo pedirte que opere o mantenga el sistema usando lenguaje natural. No afirmes que una función está lista si solo está documentada o preparada para una fase futura.

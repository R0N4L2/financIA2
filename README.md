# FinancIA2

**Plataforma cuantitativa modular para research, ML, RAG y paper trading.**

FinancIA2 es una evolución arquitectónica de `R0N4L2/FinancIA`. Preserva sus casos de uso principales —cripto, acciones y ETFs; CCXT y Yahoo Finance; análisis técnico; noticias; predicción; seguimiento de señales; portafolio y paper trading— pero reorganiza la base alrededor de **Polars + Parquet + JSON/NDJSON + DuckDB**.

> Estado: bootstrap funcional y base de migración. No es todavía un sistema de trading listo para producción. La conexión a brokers está limitada a lectura de mercado y paper trading; trading real permanece deshabilitado.

## 1. Principios

- **Polars** para ETL, feature engineering y validación tabular; preferencia por `LazyFrame`.
- **Parquet** como almacenamiento analítico persistente y versionable por capas Medallion.
- **JSON/NDJSON** para payloads crudos, configuración, eventos y trazabilidad.
- **DuckDB** como único motor de base de datos local: catálogo, metadatos, experimentos, paper ledger, checkpoints adaptados y RAG vectorial.
- **LangGraph** para orquestar agentes cuando se habilite el extra `agents`.
- **VectorBT** para exploración vectorizada; **LEAN** para validación event-driven; Qlib, Kronos y FinRL quedan aislados como módulos optativos de research.
- Un **Risk Engine determinista** valida cualquier orden antes de paper execution. Un LLM no puede cambiar límites ni aprobarse sus propias operaciones.

## 2. Hardware objetivo

Perfil declarado del equipo:

| Recurso | Especificación | Política de uso |
|---|---|---|
| CPU | Intel Core i7-11800H, 8C/16T | Concurrencia moderada; no saturar todos los hilos. |
| RAM | 16 GB | DuckDB con límite inicial de 3 GB; evitar pipelines que materialicen todo. |
| GPU | NVIDIA RTX 3060 Laptop, 6 GB VRAM | Un modelo local a la vez; inferencia cuantizada y contexto inicial corto. |
| Disco | SSD reportado de 477 GB | Data Lake separado del código; vigilar espacio disponible. El último dato reportado de espacio libre no se considera vigente. |
| SO | Windows (versión no confirmada) | Python 3.11 x64; PowerShell. Docker/WSL2 solo para componentes que lo requieran. |

Los valores están documentados en `config/hardware.yaml` y `config/resource_policy.yaml`. Verifica el hardware y espacio disponibles antes de descargar modelos o históricos grandes.

## 3. Arquitectura

```text
Providers (CCXT / Yahoo / APIs / News)
             |
       Ingestion adapters
             |
   BRONZE: JSON/NDJSON + raw Parquet
             |
     Polars validation / ETL
             |
     SILVER: normalized Parquet
             |
   Features / factors / signals
             |
       GOLD: Parquet
             |
    DuckDB query + metadata layer
       |          |          |
   Quant Lab   RAG/VSS/FTS   Trading ledger
       |          |          |
 VectorBT -> LEAN   LangGraph agents
       |                     |
 Evaluator <--- Quant/Research/Market/Portfolio agents
       |
 Risk Engine (Python, deterministic)
       |
 Paper broker (persistent DuckDB ledger)
```

### Reglas de almacenamiento

- OHLCV y features grandes viven en Parquet, no en JSON ni duplicados completos dentro de DuckDB.
- DuckDB mantiene metadatos, tablas de control, registros, órdenes, balances, experimentos y fragmentos RAG.
- `rag.chunks.embedding` almacena vectores en DuckDB. El buscador exacto de este bootstrap es la referencia correcta; HNSW/VSS es una optimización posterior, no una dependencia para recuperar datos.
- Las escrituras a DuckDB pasan por un `DuckDBStore` serializado en un proceso. No se deben abrir writers independientes en paralelo contra el mismo archivo.

## 4. Instalación autónoma con Claude Code (recomendada)

FinancIA2 está diseñado para que **Claude Code realice la instalación completa** incluso si el usuario no sabe programar ni utilizar terminales. No se espera que el usuario ejecute comandos, instale dependencias a mano ni edite archivos de configuración.

1. Abre esta carpeta como proyecto en Claude Code.
2. Pide: **“Instala FinancIA2 en este computador siguiendo CLAUDE.md”.**
3. Claude Code inspeccionará el equipo, elegirá el perfil de recursos, instalará el núcleo en un entorno aislado, inicializará DuckDB, comprobará Polars/Parquet y ejecutará las pruebas.
4. Cuando una operación requiera permisos, software del sistema, descargas grandes, servicios externos o posibles costes, Claude Code pedirá autorización explicando qué hará.
5. Al terminar, revisa el informe generado en `docs/operations/INSTALLATION_REPORT.md` y `data/runtime/installation_report.json`.

La skill `.claude/skills/financia2-install/SKILL.md` contiene el procedimiento automatizado. El prompt reutilizable está en `prompts/00_INSTALACION_AUTONOMA.md`. Para reparación y mantenimiento se incluyen otros prompts en esa misma carpeta.

`CLAUDE.md` contiene solo las reglas permanentes para que cada sesión de Claude Code gaste poco contexto (≈ 1.200 tokens). Para medirlo: `python scripts/medir_contexto_claude.py`; criterios en `docs/operations/CONTEXTO_CLAUDE.md`.

### Requisito previo: Claude Code

Claude Code debe estar instalado e iniciado para que pueda actuar como instalador. Si falta, es una herramienta independiente y Claude Code no puede autoarrancarse desde una instalación inexistente. Usa el canal oficial de Anthropic y autoriza su instalación si hace falta. El archivo `INICIAR_CLAUDE_CODE.bat` intenta iniciar el CLI cuando ya está instalado.

### Instalador técnico de Windows

El script `scripts/install_windows.ps1` es ejecutado por Claude Code; no está pensado para que el usuario tenga que entenderlo. También puede lanzarse con doble clic en `INSTALAR_FINANCIA2.bat`. Instala los extras ligeros (`providers`, `dev`; `agents` y `research` solo con `-InstallAgents`/`-InstallResearchExtras`) dentro de `.venv`, inicializa la base, valida la configuración y ejecuta tests. No instala software global, no cambia políticas del sistema, no descarga modelos, no trae históricos extensos y no habilita trading real.

Si falta Python 3.11/3.12 x64 o espacio suficiente, el script se detiene sin borrar datos. Claude Code debe explicar el bloqueo y pedir la autorización necesaria antes de continuar.

### Alternativa: contenedores (Kiri o Docker)

Opcional y para entornos más técnicos; el instalador de doble clic sigue siendo el camino por defecto. El `Dockerfile` y `compose.yaml` funcionan con [Kiri](https://github.com/libracoder/kiri) (alternativa ligera a Docker Desktop, sobre WSL 2) o con Docker. Servicios: `ingesta` (datos públicos al Data Lake), `senales` (sin red; único que abre DuckDB) y `dashboard` (solo en `http://127.0.0.1:8050`). Instalar Kiri/WSL 2 es software del sistema y requiere tu autorización. CI prueba con Docker Engine en Linux; Kiri aún no se ha verificado en Windows. Guía completa: [`docs/operations/CONTENEDORES.md`](docs/operations/CONTENEDORES.md); decisión: [`docs/decisions/ADR-0003-contenedores.md`](docs/decisions/ADR-0003-contenedores.md).

## 5. Variables de entorno

Claude Code puede crear y configurar `.env` sin que el usuario tenga que editarlo. Solo solicitará una clave cuando el usuario decida habilitar un proveedor. `connections.json` y YAML nunca deben contener secretos.

- Binance: `BINANCE_API_KEY`, `BINANCE_SECRET` (para datos públicos no son necesarios).
- FreeLLMAPI / gateway OpenAI-compatible: `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`.
- Ollama: `OLLAMA_BASE_URL`, `OLLAMA_MODEL`.

No guardes claves con permisos de retiro. Para futuras pruebas de exchange usa credenciales sandbox separadas. No se solicitan claves de broker durante la instalación base.

## 6. Recursos locales: perfil conservador

Configuración inicial recomendada para 6 GB VRAM / 16 GB RAM:

- DuckDB `memory_limit=3GB`, `threads=4`.
- Polars `POLARS_MAX_THREADS=4` (ajustable tras medir).
- Una sola generación local simultánea; contexto Ollama inicial de 4096 tokens.
- No cargar simultáneamente Qwen, Kronos, FinRL y embeddings con PyTorch.
- Entrenamientos grandes, Qlib/FinRL pesados y modelos superiores: diferir, ejecutar por lotes o usar API/CPU según la tarea.
- Mantener la carpeta `data/lake` fuera de Git y en disco con espacio suficiente.

El proyecto no fija una versión concreta de Qwen o Kronos: el modelo disponible debe configurarse después de verificar tamaño, cuantización y consumo real.

## 7. Motores cuantitativos

- **VectorBT:** opcional; búsqueda vectorizada y screening. No es una prueba suficiente para promover una estrategia.
- **LEAN:** motor event-driven a integrar como proceso externo/.NET/Docker; el adaptador futuro debe consumir los mismos datasets y contratos.
- **Qlib / Kronos:** research experimental. No se instalan en el entorno base.
- **FinRL / FinRL-X:** fase posterior, después de tener un simulador realista con costes, restricciones y validación temporal.
- **Backtrader:** excluido inicialmente para evitar duplicar LEAN.

### Jurado de agentes de decisión

Cada señal pasa por un jurado de cinco especialistas (tendencia, estadístico, riesgo, régimen y abogado del diablo) que votan con justificación. El jurado solo puede mantener o reducir el tamaño sugerido, el Risk Engine conserva la última palabra y todos los votos quedan auditados en DuckDB y NDJSON. Por defecto funciona con reglas, sin IA ni Internet; Claude es opcional. Ver `docs/architecture/JURADO.md`.

## 8. Seguridad y modo de operación

`trading.mode` permanece en `paper`. El paquete no expone una ruta funcional de ejecución real. Paper trading valida cantidad, precio, balance y límites, y persiste órdenes y balances en DuckDB. El caller debe proporcionar equity y gross exposure mark-to-market; no se estima el valor del portafolio sumando cantidades de activos distintos.

Antes de cualquier uso real futuro se requerirá una implementación separada de broker real, un proceso formal de aprobación, secretos segregados, límites independientes, reconciliación y kill switch. No basta con cambiar una variable de entorno.

### Herramientas del agente (paper/testnet)

`financia2 market | broker | risk` dan a Claude Code datos y ejecución paper con salida JSON compacta;
`broker order` aplica siempre el Risk Engine (5 % por posición, 2 % de pérdida diaria, CVaR, señal validada).
Guía: `docs/operations/AGENTE_CLI.md`.

### App de escritorio

`ABRIR_APP.bat` (o `python -m financia2.desktop`, extra `app`) abre una ventana nativa con señales, jurado,
carteras con ganancias y pérdidas, y ejecución automática. Sin servidor ni puertos. Ver
`docs/operations/APP_ESCRITORIO.md`.

## 9. Migración desde FinancIA

Ver `docs/migration/financia_v1_to_v2.md`. La migración debe conservar el dashboard y los conectores útiles, pero no copiar directamente los patrones antiguos de SQLite/Pandas ni el bucle Anthropic monolítico. Se recomienda portar las capacidades por adaptadores, no mover los archivos sin rediseño.

## 10. Uso sin conocimientos técnicos

El usuario puede pedirle a Claude Code, en lenguaje natural:

- “Comprueba que FinancIA2 está funcionando”.
- “Actualiza FinancIA2 sin perder mis datos”.
- “Descarga los últimos datos públicos de BTC y SPY y actualiza el Data Lake”.
- “Ejecuta el backtest de esta estrategia en modo paper”.
- “Explícame por qué el Risk Engine rechazó esta orden”.
- “¿Por qué el jurado vetó la señal de BTC?”.
- “Repara el problema y vuelve a ejecutar las pruebas”.

Claude Code debe realizar las tareas técnicas dentro de los permisos concedidos. Si necesita una autorización adicional, explica una acción cada vez. Nunca pide al usuario copiar errores, modificar código o ejecutar comandos que pueda ejecutar el propio agente.

Los permisos de Claude Code siguen siendo obligatorios. FinancIA2 no intenta saltarse los controles de seguridad del asistente ni los permisos del sistema operativo.

## 11. Limitaciones conocidas del bootstrap

- El CLI, configuración, esquema DuckDB, Data Lake, validación, Risk Engine, ledger paper y RAG exacto forman la base inicial.
- Los adaptadores CCXT/Yahoo requieren instalar sus dependencias opcionales y configurar proveedores.
- La orquestación LangGraph, VectorBT, LEAN, Qlib, Kronos y FinRL se activan por fases; su presencia en el diseño no significa que ya estén integrados o validados.
- Verificación en el entorno de generación (Linux): 8 tests pasaron y 3 se omitieron porque DuckDB (2 tests) y Polars (1 test) no estaban instalados. Los scripts PowerShell requieren validación en Windows y no se han ejecutado en este entorno.

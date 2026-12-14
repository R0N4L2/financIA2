# FinancIA2 en contenedores (Kiri o Docker) — opcional

> **Resumen en una línea:** si ya instalaste FinancIA2 con doble clic en `INSTALAR_FINANCIA2.bat`, **no necesitas nada de esta página**. Los contenedores son una alternativa para quien quiera dejar FinancIA2 funcionando de forma aislada y automática, o para equipos más técnicos.

## 1. ¿Qué es un contenedor y cuándo conviene?

Un **contenedor** es como una “caja” cerrada que lleva dentro FinancIA2 con su propio Python y sus librerías. No se mezcla con lo que tengas instalado en Windows y se puede borrar o recrear sin tocar tus datos (los datos viven aparte, en “volúmenes”).

| Situación | Recomendación |
|---|---|
| Quieres usar FinancIA2 en tu PC con Windows sin complicaciones | **Instalador de doble clic** (`INSTALAR_FINANCIA2.bat`). Es el camino por defecto. |
| Quieres que la descarga de datos y las señales se repitan solas cada pocas horas, aisladas del resto del sistema | Contenedores (esta página). |
| Vas a usar un servidor Linux o un equipo compartido | Contenedores. |
| Quieres entrenar modelos de *deep learning* con la tarjeta gráfica RTX 3060 | Instalación nativa en Windows (ver sección 9). |

Todo sigue en **modo paper (simulado)**. Los contenedores no habilitan trading real.

## 2. Qué es Kiri

[Kiri](https://github.com/libracoder/kiri) es un programa de código abierto (licencia Apache-2.0, escrito en Rust) que sustituye a Docker Desktop con un consumo menor. En Windows 10/11 funciona sobre **WSL 2** (el “subsistema Linux” de Windows) y se instala con un archivo `.msi`. Habla el mismo “idioma” que Docker (la API de Docker Engine), así que los archivos `Dockerfile` y `compose.yaml` de FinancIA2 sirven tanto para Kiri como para Docker.

**Honestidad sobre las pruebas:** FinancIA2 se prueba automáticamente (CI) con **Docker Engine en Linux**. **Kiri no se ha probado todavía en el computador del usuario.** Es compatible en diseño, pero la primera ejecución real con Kiri debe considerarse una prueba; si algo falla, Claude Code lo diagnosticará o propondrá usar el instalador de doble clic.

## 3. Instalar Kiri en Windows (lo hace Claude Code, con tu permiso)

Instalar Kiri y WSL 2 es **software del sistema**. Según las reglas de FinancIA2 (`CLAUDE.md`), Claude Code **debe pedirte autorización antes** y explicarte:

- qué se instala (WSL 2 y Kiri),
- que requiere Internet y algo de espacio en disco (WSL 2 + la imagen de Linux + la imagen de FinancIA2: calcula varios GB; Claude Code medirá el espacio libre antes),
- que **activar WSL 2 puede pedir permisos de administrador y un reinicio** de Windows.

Si no autorizas, nada cambia: sigues usando el instalador de doble clic.

Pasos técnicos (los ejecuta Claude Code tras tu permiso):

1. Comprobar si WSL 2 ya está activo: `wsl --status`. Si no lo está: `wsl --install` (pide administrador y suele requerir reiniciar).
2. Descargar el instalador `.msi` de Kiri desde su página oficial de *releases* en GitHub e instalarlo.
3. Verificar: `kiri doctor`.
4. Opcional, para usar los comandos `docker` apuntando a Kiri: `docker context use kiri` (requiere tener la herramienta de línea de comandos `docker`).

## 4. Uso diario

Todos los comandos se ejecutan en la carpeta de FinancIA2 (donde está `compose.yaml`). Claude Code puede hacerlo por ti si le dices, por ejemplo, “arranca FinancIA2 en contenedores”.

### Preparar la configuración (una sola vez)

Copia `.env.contenedores.example` como **`.env.contenedores`** (no como `.env`).

> ¿Por qué no `.env`? Docker/Kiri Compose lee `.env` automáticamente, pero en FinancIA2 ese archivo puede contener claves del modo nativo. Para que **ningún secreto entre en los contenedores**, usa siempre `--env-file .env.contenedores`.

### Comandos

| Acción | Con Kiri | Con Docker |
|---|---|---|
| Construir y arrancar todo en segundo plano | `kiri compose --env-file .env.contenedores up -d --build` | `docker compose --env-file .env.contenedores up -d --build` |
| Ver qué está corriendo y su salud | `kiri compose --env-file .env.contenedores ps` | `docker compose --env-file .env.contenedores ps` |
| Ver los mensajes (logs) | `kiri compose --env-file .env.contenedores logs -f senales` | `docker compose --env-file .env.contenedores logs -f senales` |
| Detener (los datos se conservan) | `kiri compose --env-file .env.contenedores down` | `docker compose --env-file .env.contenedores down` |
| Construir solo la imagen | `kiri build -t financia2:local .` | `docker build -t financia2:local .` |

**Nunca** uses `down -v`: la opción `-v` borra los volúmenes, es decir, tus datos.

Si `kiri compose` no aceptara alguna opción, la alternativa es `docker context use kiri` y después los comandos de la columna Docker.

### Abrir el dashboard

Abre en el navegador: **http://127.0.0.1:8050**

Solo es accesible desde tu propio computador (no desde la red). Con Kiri el tráfico del puerto pasa por un relé en espacio de usuario; para una página web estática como esta no hay diferencia práctica.

## 5. Qué hace cada servicio

| Servicio | Qué hace | Red | DuckDB |
|---|---|---|---|
| `ingesta` | Cada `FINANCIA2_INTERVALO_MINUTOS` (por defecto 360 = 6 horas) descarga datos públicos (CCXT para cripto, Yahoo Finance para acciones/ETF) y los guarda en el Data Lake: NDJSON en *bronze* y Parquet en *silver*. | Sí (solo datos públicos) | No la toca |
| `senales` | Lee los datos más recientes de *silver*, calcula señales validadas con *walk-forward* y un backtest, escribe en DuckDB y en *gold*, y genera el HTML del dashboard. | **Ninguna** (`network_mode: none`, totalmente offline) | Es el **único** que la abre |
| `dashboard` | Sirve el HTML estático en `http://127.0.0.1:8050`. | Solo localhost | No |
| `investigacion` (perfil opcional) | Imagen con extras de investigación en CPU, offline. | Ninguna | — |
| `investigacion-gpu` (perfil `gpu`) | Igual pero con GPU NVIDIA. Requiere Docker Engine + NVIDIA Container Toolkit. **No funciona con Kiri.** | — | — |

Los perfiles opcionales se activan con `--profile investigacion` o `--profile gpu`.

## 6. Cambiar activos o frecuencia

Edita `.env.contenedores` (o pídeselo a Claude Code):

- `FINANCIA2_SIMBOLOS` — activos separados por espacio. Por defecto: `BTC/USDT ETH/USDT SPY`.
- `FINANCIA2_EXCHANGE` — exchange de cripto para CCXT (por ejemplo `binance` o `coinbase`).
- `FINANCIA2_INTERVALO_MINUTOS` — cada cuántos minutos se descargan datos (por defecto 360).
- `FINANCIA2_PUERTO_DASHBOARD` — puerto local del dashboard (por defecto 8050).
- `FINANCIA2_EXTRAS` — extras de Python incluidos en la imagen (por defecto `providers`; para ML: `providers,research`). Cambiarlo exige reconstruir la imagen (`up -d --build`).

Después vuelve a ejecutar el comando de arranque (`up -d`, con `--build` si cambiaste `FINANCIA2_EXTRAS`).

## 7. Dónde están tus datos y cómo hacer copia

Los datos no están dentro de la “caja”, sino en **volúmenes con nombre**:

- `financia2-lake` — Data Lake Parquet/NDJSON (bronze/silver/gold).
- `financia2-runtime` — DuckDB, latidos (*heartbeats*) de las tareas en `data/runtime/jobs/`.
- `financia2-web` — HTML del dashboard.

Compose antepone el nombre del proyecto, así que en la práctica se llaman, por ejemplo, **`financia2_financia2-lake`**. Compruébalo con `docker volume ls` (o `kiri volume ls`, si tu versión lo admite).

Copia de seguridad del Data Lake a un archivo `.tar.gz` en la carpeta actual (con Docker; con Kiri tras `docker context use kiri`):

```bash
docker run --rm -v financia2_financia2-lake:/d:ro -v "$PWD":/b alpine \
  tar czf /b/financia2-lake-backup.tar.gz -C /d .
```

En PowerShell sustituye `"$PWD"` por `"${PWD}"`. Repite con `financia2_financia2-runtime` para DuckDB (mejor con los servicios detenidos para que el archivo DuckDB esté consistente).

Para sacar un archivo concreto de un servicio en marcha:

```bash
docker compose --env-file .env.contenedores cp senales:/app/data/web/index.html ./dashboard.html
```

Los datos de contenedores y los de la instalación nativa (`data/` de la carpeta) son **independientes**: no se mezclan ni se sobrescriben.

## 8. Actualizar

1. Obtén la nueva versión de FinancIA2 (Claude Code puede hacerlo).
2. `kiri compose --env-file .env.contenedores up -d --build` (o el equivalente con `docker`).

Los volúmenes se conservan. Antes de una actualización grande, haz la copia de la sección 7.

## 9. Modelos de ML, estadísticos (MCMC) y GPU

- **ML clásico y modelos estadísticos en CPU** — *gradient boosting* de scikit-learn, regresiones, y modelos bayesianos con **MCMC** (por ejemplo PyMC o NumPyro). El muestreo MCMC es mayormente **intensivo en CPU**, no en GPU, así que funciona bien en la imagen CPU del perfil `investigacion` (y con Kiri). Hoy el extra `research` trae scikit-learn, vectorbt y ta; PyMC/NumPyro se añadirían bajo demanda, con autorización, porque aumentan el tamaño de la imagen.
- **Deep learning con GPU** (redes neuronales grandes, Kronos, modelos tipo Transformer) — Kiri **no documenta soporte de GPU**. Opciones:
  1. **Nativo en Windows** con la RTX 3060 (recomendado para este equipo).
  2. **Docker Engine + NVIDIA Container Toolkit** con el perfil `gpu` (servicio `investigacion-gpu`), típicamente en Linux.
- Límites de este equipo (6 GB VRAM, 16 GB RAM): un solo trabajo pesado a la vez; no cargar LLM, Kronos, embeddings y entrenamiento simultáneamente (ver `docs/decisions/ADR-0002-local-compute.md`).
- Un modelo que mejora el backtest **no garantiza** mejores resultados futuros. Toda validación es cronológica (*walk-forward*), con costes incluidos.

## 10. Solución de problemas

| Síntoma | Causa probable | Solución |
|---|---|---|
| Kiri dice que WSL no está habilitado | WSL 2 no instalado/activado | Claude Code pide permiso y ejecuta `wsl --install` (administrador + reinicio). |
| “port is already allocated” / el dashboard no abre | El puerto 8050 está ocupado | Cambia `FINANCIA2_PUERTO_DASHBOARD` (por ejemplo 8051) y vuelve a arrancar; abre `http://127.0.0.1:8051`. |
| Error “Read-only file system” | Los contenedores tienen el sistema de archivos en solo lectura (seguridad); solo se escribe en los volúmenes | Es intencional. Si un comando nuevo necesita escribir en otra ruta, hay que ajustar el `compose.yaml`, no quitar la protección. |
| Servicio en estado `unhealthy` | El latido de la tarea (`financia2 ciclo-estado <tarea>`) está viejo o falló el último ciclo | Mira `logs` del servicio. Para `senales`, suele ser que `ingesta` aún no ha descargado datos: espera a su primer ciclo. |
| Binance responde error 451 / bloqueo | Binance bloquea IPs de EE. UU. (pasa en servidores en la nube) | `FINANCIA2_EXCHANGE=coinbase` y símbolos en USD, por ejemplo `BTC/USD ETH/USD SPY`. |
| `senales` no descarga nada | Es intencional: no tiene red | Los datos los trae `ingesta`. |
| Falta memoria | Límites: ingesta 1 GB / 1 CPU, senales 4 GB / 4 CPU, dashboard 256 MB | Reduce el número de símbolos o pide a Claude Code ajustar los límites tras medir. |

## 11. Seguridad

- Solo **modo paper**. Ningún contenedor puede enviar órdenes reales.
- **Sin secretos en los contenedores**: usa `.env.contenedores`, que solo contiene símbolos, exchange e intervalos. No pongas claves ahí.
- El dashboard escucha **solo en 127.0.0.1** (tu propio equipo) y sirve archivos estáticos de un volumen montado en solo lectura.
- `senales`, el servicio que abre DuckDB y calcula señales, **no tiene red**.
- Endurecimiento: usuario no-root (uid 10001), sistema de archivos de solo lectura, sin privilegios (`cap_drop: ALL`, `no-new-privileges`) y límites de memoria/CPU.

---

## 12. Sección técnica

### Imagen (`Dockerfile`)

Multi-etapa sobre `python:3.11-slim-bookworm`:

- `builder` — instala el paquete y los extras indicados en `ARG EXTRAS` (por defecto `providers`; para ML `EXTRAS=providers,research`).
- `test` — ejecuta `pytest` (`docker build --target test -t financia2:test . && docker run --rm financia2:test`).
- `runtime` — imagen final, usuario no-root uid 10001, `ENTRYPOINT ["financia2"]`. La variable `FINANCIA2_HOME` indica la raíz del proyecto (donde está `config/`).

### CLI usada por los servicios

- `financia2 ingesta [SIMBOLOS] [--csv PATH]` — descarga (o importa CSV) a bronze/silver.
- `financia2 senales --fuente lake|descarga` — `lake` lee silver sin red; `descarga` es el modo nativo clásico.
- `financia2 ciclo {ingesta|senales} [--una-vez] [--cada-minutos N]` — bucle con latido JSON en `data/runtime/jobs/`.
- `financia2 ciclo-estado {tarea}` — usado por los *healthchecks*.
- `financia2 servir-dashboard` — servidor HTTP estático.

Ejecución puntual, por ejemplo:

```bash
docker compose --env-file .env.contenedores run --rm ingesta ciclo ingesta --una-vez
docker compose --env-file .env.contenedores run --rm senales ciclo senales --una-vez
```

### Por qué esta división de servicios

DuckDB admite **un solo proceso escritor** por archivo. Por eso solo `senales` abre DuckDB; `ingesta` escribe únicamente archivos Parquet/NDJSON nuevos, y `dashboard` sirve HTML estático. Ver `docs/decisions/ADR-0003-contenedores.md`.

### Prueba de humo

`scripts/smoke_contenedores.sh` construye y ejecuta los servicios con datos sintéticos (`scripts/generar_ohlcv_sintetico.py`) bajo el proyecto `financia2-smoke`, sin red externa y **sin tocar los volúmenes reales**. Usa la variable `DOCKER` (por defecto `docker`):

```bash
bash scripts/smoke_contenedores.sh            # Docker
DOCKER=kiri bash scripts/smoke_contenedores.sh  # Kiri (no verificado aún en Windows)
```

### CI

El job `contenedores` de `.github/workflows/ci.yml` (Ubuntu, Docker Engine) valida `compose.yaml`, construye las etapas `test` y `runtime`, ejecuta `validate-config`, `doctor` y la prueba de humo. Un paso adicional, no bloqueante, ejecuta `ingesta` y `senales` con datos públicos reales vía Coinbase y Yahoo.

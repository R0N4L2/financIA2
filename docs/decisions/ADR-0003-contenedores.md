# ADR-0003 — Soporte opcional de contenedores (compatible con Kiri y Docker)

- Estado: aceptada como alternativa opcional. El instalador de doble clic (`INSTALAR_FINANCIA2.bat`) sigue siendo el camino por defecto.
- Fecha: 2026-12.
- Relacionadas: ADR-0001 (plataforma de datos local), ADR-0002 (presupuesto de cómputo local).

## Contexto

- El usuario objetivo no es técnico y usa Windows 11 (i7-11800H, 16 GB RAM, RTX 3060 6 GB). La instalación nativa en `.venv` ya funciona y está probada en CI (Windows y Linux).
- Se pidió poder ejecutar la ingesta de datos y las señales de forma periódica y aislada, con una alternativa más ligera que Docker Desktop: [Kiri](https://github.com/libracoder/kiri) (Apache-2.0, Rust, WSL 2 en Windows, API compatible con Docker Engine, `kiri compose`, `kiri build`, `kiri doctor`; el tráfico de puertos publicados se retransmite en espacio de usuario; sin soporte de GPU documentado).
- DuckDB admite **un único proceso escritor** por archivo (ADR-0001). Varios contenedores abriendo la misma base en escritura provocarían bloqueos o corrupción.
- `CLAUDE.md` exige autorización explícita para instalar WSL 2, Kiri, Docker u otro software del sistema, y prohíbe secretos en el repositorio.

## Decisión

1. Añadir un `Dockerfile` multi-etapa (`builder` → `test` → `runtime`) sobre `python:3.11-slim-bookworm`, usuario no-root uid 10001, `ARG EXTRAS` (por defecto `providers`) y `ENTRYPOINT financia2`.
2. Añadir `compose.yaml` portable (sin extensiones específicas de un runtime) con tres servicios y dos perfiles opcionales:
   - `ingesta`: con red, descarga datos públicos (CCXT/Yahoo) a bronze NDJSON y silver Parquet. **No abre DuckDB.**
   - `senales`: `network_mode: none`. Lee silver, valida con walk-forward, hace backtest, escribe DuckDB y gold, y genera el HTML del dashboard. **Único proceso que abre DuckDB.**
   - `dashboard`: sirve archivos estáticos desde un volumen de solo lectura, publicado solo en `127.0.0.1:8050`.
   - Perfiles `investigacion` (CPU, offline) y `gpu` (`investigacion-gpu`, requiere Docker Engine + NVIDIA Container Toolkit; no Kiri).
3. Endurecimiento por defecto: rootfs de solo lectura, `cap_drop: ALL`, `no-new-privileges`, límites de memoria/CPU acordes con ADR-0002, volúmenes con nombre (`financia2-lake`, `financia2-runtime`, `financia2-web`) y healthchecks basados en latidos JSON (`financia2 ciclo-estado`).
4. Configuración de contenedores en `.env.contenedores` (vía `--env-file`), separada del `.env` nativo que puede contener secretos.
5. CI: job `contenedores` con Docker Engine en Ubuntu (configuración, etapa de tests, imagen runtime, `validate-config`, `doctor`, prueba de humo con datos sintéticos) y un paso no bloqueante con datos públicos reales.

### Por qué el límite de un escritor DuckDB determina la división

Separar descarga (con red, solo archivos Parquet/NDJSON nuevos) de cálculo (sin red, único dueño de DuckDB) evita escritores concurrentes sin necesitar un servidor de base de datos. El dashboard no consulta DuckDB: sirve HTML ya generado, de modo que tampoco abre conexiones de lectura que compitan con el escritor. Como efecto secundario, el servicio que procesa datos y mantiene el ledger paper queda aislado de Internet, y el contenido externo (no confiable) solo entra a través de un proceso que no toca la base.

## Alternativas consideradas

- **Docker Desktop**: compatible y bien documentado, pero más pesado en un portátil de 16 GB y con condiciones de licencia para ciertas organizaciones. Sigue siendo válido: los mismos archivos funcionan con él.
- **Podman** (Podman Desktop / `podman compose`): sin demonio y rootless, pero su compatibilidad con Compose en Windows es menos homogénea y añadiría otra variante a probar. No se excluye; no se documenta como camino principal.
- **Solo nativo (sin contenedores)**: más simple y es el camino por defecto, con acceso directo a la GPU. No ofrece aislamiento de red por proceso ni una ejecución periódica autocontenida; por eso se añade la opción de contenedores sin sustituirla.
- **Un único contenedor con todo**: más simple, pero mezcla red y DuckDB en el mismo proceso y no permite dejar el cálculo offline.
- **Servidor de base de datos (PostgreSQL, etc.)** para permitir varios escritores: rechazado por ADR-0001 y `CLAUDE.md`.

## Consecuencias

- Positivas: aislamiento y reproducibilidad; `senales` sin red; mismo artefacto para Kiri, Docker Desktop y Docker Engine en Linux; pruebas de contenedores en CI.
- Negativas: requiere WSL 2 y un runtime (Kiri o Docker) con autorización del usuario, posible administrador y reinicio; ocupa varios GB; los datos en volúmenes son independientes de los de la instalación nativa; la GPU no está disponible con Kiri.
- Riesgos/pendientes: **Kiri no se ha verificado en el equipo del usuario**; CI solo prueba Docker Engine en Linux. La primera ejecución con Kiri en Windows debe tratarse como prueba y registrarse. Los nombres reales de los volúmenes llevan el prefijo del proyecto Compose (por ejemplo `financia2_financia2-lake`).
- Documentación de uso: `docs/operations/CONTENEDORES.md`.

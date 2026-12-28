---
name: financia2-install
description: Instalar, actualizar o verificar FinancIA2 e informe de instalación.
---

# Instalador autónomo de FinancIA2

Objetivo: dejar FinancIA2 operativo haciendo tú todo lo técnico. El usuario solo autoriza (reglas en `CLAUDE.md`). La instalación es idempotente: repetirla no borra datos, no duplica registros, no recrea credenciales ni pisa configuración personal.

## A. Inventario (solo lectura, sin benchmarks largos)
SO/versión/arquitectura y shell; CPU, núcleos, RAM total/libre; GPU, VRAM y driver (`nvidia-smi` si existe, nunca instalar driver); espacio libre del disco del proyecto; Python (3.11/3.12 x64), pip, Git, Claude Code; DNS/HTTPS sin enviar datos privados; estado de `.venv`, `.env`, configuración, DuckDB y Data Lake.

## B. Perfil de hardware
Base `config/hardware.yaml` y `config/resource_policy.yaml`; mandan los valores medidos.
- `minimum`: núcleo CPU, DuckDB, Polars y paper; sin modelo local.
- `balanced` (16 GB, referencia): DuckDB 2–3 GB, Polars 4 hilos, un backtest pesado y una inferencia local a la vez.
- `recommended` (≥32 GB, ≥8 GB VRAM) / `high`: subir límites solo tras benchmark, con margen para el SO.
- RAM < 8 GB o disco < 8 GB libres: no descargar nada; proponer opciones sin borrar datos.

## C. Instalación
1. Confirma que es FinancIA2 (`pyproject.toml`).
2. Sin Python 3.11/3.12 x64: pide autorización para instalarlo desde fuente oficial.
3. Windows: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install_windows.ps1 -NonInteractive` (añade `-AllowPythonInstall` solo si autorizó Python vía winget; `-InstallAgents`/`-InstallResearchExtras` solo bajo demanda). El usuario también puede usar `INSTALAR_FINANCIA2.bat`. Nunca cambies la ExecutionPolicy global. Linux/WSL: `bash scripts/install_linux.sh` (`--allow-python-install` solo si autorizó uv y Python 3.12 en su usuario; `--agents`/`--research` bajo demanda). macOS: sin script; equivalente con las mismas garantías.
4. Todo en `.venv` del proyecto; extras `providers`, `agents`, `dev` y `speed` (Numba, ~35 MB, opcional; si falla, seguir sin él); nunca `all`. `ml`, `alertas` y `jurado-llm` solo bajo demanda (`jurado-llm` exige además `jury.llm.authorized: true`). Sin PyTorch, CUDA, Docker, WSL2, LEAN, Qlib ni FinRL en el bootstrap.
5. `.env` solo si no existe (desde `.env.example`); nunca reemplazarlo.
6. Crea carpetas de datos/logs del proyecto e inicializa DuckDB con la CLI (backup antes de migrar).

## D. Opcionales (solo con autorización, explicando tamaño y uso)
Ollama/LLM local (ofrecer local vs API), embeddings locales (por defecto búsqueda exacta), VectorBT/LEAN/Qlib/Kronos/FinRL, Docker/WSL2/.NET/CUDA, históricos extensos (solo rango y activos autorizados). Con 6 GB VRAM: modelo pequeño cuantizado, contexto 4096, una inferencia a la vez; no cargar juntos LLM, Kronos, embeddings y entrenamiento; medir la VRAM, no prometerla.

## E. Secretos y proveedores
La instalación no necesita API keys ni claves de broker. Datos públicos (CCXT/Yahoo) respetando el consentimiento de conectividad. APIs de LLM externas requieren autorización de envío y pueden gastar cuota. Si el usuario quiere guardar una clave: entrada local oculta o almacén seguro, fuera de Git y logs, sin repetirla.

## F. Pruebas de aceptación (ejecutadas, con resumen real)
`financia2 doctor`, `financia2 validate-config`, `pytest -q`; paquete importable desde `.venv`; DuckDB consultable; Parquet lectura/escritura en lake temporal; Polars lazy; Risk Engine rechaza cantidades/precios no positivos y límites excedidos; paper broker persiste y restaura; modo `paper` activo y trading real deshabilitado. Si algo falla: diagnostica y corrige; si no puedes sin privilegios, explica el bloqueo. Nunca declares éxito parcial como completo.

## G. Informe y entrega
Escribe `data/runtime/installation_report.json` y `docs/operations/INSTALLATION_REPORT.md` con: fecha/hora y SO; CPU/RAM/GPU/VRAM/disco; perfil y límites; Python, paquetes y versiones; componentes instalados/omitidos y motivo; tests y resultado exacto; conexiones comprobadas; autorizaciones pedidas/denegadas; advertencias y pendientes. Sin claves, tokens ni cookies.

Responde al usuario: estado (completado/parcial/bloqueado), qué quedó verificado, qué no y por qué, si usa APIs externas, modo actual (paper) y cómo pedirte la próxima tarea en lenguaje natural. No presentes como instalado lo que solo está en la arquitectura.

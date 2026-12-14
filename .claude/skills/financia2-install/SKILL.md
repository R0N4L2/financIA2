---
name: financia2-install
description: Instala, configura, verifica o repara FinancIA2 de forma autónoma para usuarios sin conocimientos técnicos. Usar cuando el usuario diga instalar, preparar, configurar, iniciar por primera vez, actualizar dependencias, diagnosticar o reparar FinancIA2.
---

# Instalador autónomo de FinancIA2

## Objetivo

Dejar FinancIA2 operativo en el portátil actual o en otro equipo compatible, realizando Claude Code todas las tareas técnicas que pueda ejecutar con seguridad. El usuario solo toma decisiones de autorización y configuración que no se puedan inferir sin riesgo.

## Reglas de interacción

- Hablar en español no técnico.
- No pedir al usuario abrir terminal, editar archivos, activar venv, instalar paquetes manualmente ni copiar logs.
- No hacer una lista de comandos para que el usuario los ejecute: ejecutarlos tú.
- Pedir una autorización por acción sensible, indicando alcance, motivo, coste/espacio estimado y reversibilidad.
- Respetar siempre la UI de permisos de Claude Code; no autoaceptar ni saltar permisos.
- Si el usuario niega una acción, buscar alternativa segura y continuar.

## Fase A — Inventario no destructivo

Ejecutar inspección de solo lectura:

1. SO y versión, arquitectura y shell disponible.
2. CPU, cores, RAM total/disponible.
3. GPU(s), VRAM y driver. En NVIDIA usar `nvidia-smi` si ya existe; no instalar driver.
4. Capacidad/espacio libre del disco del proyecto y carpeta de datos.
5. Python Launcher/Python, versión, arquitectura y pip.
6. Git y Claude Code CLI presentes/versión.
7. Conectividad DNS/HTTPS, sin enviar datos privados.
8. Existencia de proyecto, venv, configuración, DuckDB y Data Lake.

No ejecutes pruebas de estrés ni benchmarks largos durante el inventario.

## Fase B — Clasificar equipo

Usar `config/hardware.yaml` y `config/resource_policy.yaml` como base, pero los valores detectados mandan.

- `minimum`: puede ejecutar núcleo CPU, DuckDB, Polars y paper; sin modelo local obligatorio.
- `balanced`: 16 GB RAM y recursos comparables; DuckDB 2–3 GB, Polars hasta 4 hilos, una inferencia local y un backtest pesado a la vez.
- `recommended`: 32 GB RAM o más, GPU de 8 GB VRAM o más; aumentar límites con benchmark y mantener margen al SO.
- `high`: equipo superior; escalar por medición, sin saturación automática.

Si la RAM es inferior a 8 GB o el disco tiene menos de 8 GB libres, detener descargas y proponer opciones. No borrar datos para crear espacio.

## Fase C — Preparar instalación

1. Confirmar que el directorio corresponde a FinancIA2 y leer `pyproject.toml`.
2. Detectar Python 3.11 o 3.12 de 64 bits. Si falta, pedir autorización para instalarlo desde fuente oficial o mecanismo confiable del SO; no descargar ejecutables de sitios desconocidos.
3. Crear `.venv` dentro del proyecto. Nunca instalar dependencias del proyecto en Python global.
4. Instalar primero extras base necesarios para proveedores y agentes livianos: `providers`, `agents`, `dev` y `speed` (Numba, ~35 MB, opcional: acelera el HMM con resultados idénticos; si falla, seguir sin él). Evitar `all` y extras pesados.
5. No instalar PyTorch, sentence-transformers, CUDA Toolkit, Docker, WSL2, LEAN, Qlib o FinRL durante bootstrap.
6. Crear `.env` solo si no existe; nunca reemplazarlo. Copiar `.env.example` si corresponde.
7. Crear directorios de datos y logs sin tocar carpetas externas.
8. Inicializar DuckDB mediante el CLI.
9. Ejecutar `doctor`, `validate-config`, tests y pruebas de humo.
10. Registrar instalación.

En Windows, utilizar `scripts/install_windows.ps1`. Invocarlo desde Claude Code con `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install_windows.ps1 -NonInteractive` (añadir `-AllowPythonInstall` solo si el usuario autorizó instalar Python 3.11 de usuario vía winget; `-InstallAgents` y `-InstallResearchExtras` solo bajo demanda). El usuario también puede hacer doble clic en `INSTALAR_FINANCIA2.bat`. No cambiar ExecutionPolicy global: usar únicamente un bypass limitado al proceso si fuera necesario y permitido por el usuario. En macOS/Linux, preparar y ejecutar un equivalente específico del sistema con el mismo nivel de seguridad; no transferir al usuario comandos técnicos.

## Fase D — Componentes opcionales

No instalar automáticamente:

- Ollama o modelos LLM; primero ofrecer local vs API, explicar tamaño y consumo.
- Modelo de embeddings local; preferir inicialmente embedding API autorizada o retrieval exacto sin embeddings si no hay consentimiento.
- VectorBT/LEAN/Qlib/Kronos/FinRL; solicitar autorización y explicar dependencias/carga.
- Docker/WSL2/.NET/CUDA; solo si un componente aprobado los necesita.
- Datos históricos extensos; descargar solo el rango/activos autorizados.

Para el hardware de referencia (RTX 3060 Laptop 6 GB, 16 GB RAM), comenzar con modelo pequeño cuantizado, una inferencia local a la vez y contexto 4096. El tamaño real de VRAM debe medirse; no garantizar compatibilidad solo por conteo de parámetros.

## Fase E — Proveedores y secretos

- Para instalar no se necesitan API keys.
- CCXT/Yahoo pueden proporcionar datos públicos dentro de sus términos y límites; antes de realizar llamadas externas, respetar consentimiento de conectividad.
- FreeLLMAPI y otros proveedores externos requieren autorización de envío de prompts y pueden consumir cuota/crédito.
- No pedir claves de broker durante el bootstrap.
- Nunca pedir que el usuario pegue secretos en el chat. Si el usuario decide configurar una API key, utilizar entrada local oculta o almacén seguro, explicar dónde quedará almacenada y mantenerla fuera de Git/logs. No repetir la clave en la conversación.

## Fase F — Pruebas de aceptación

Comprobar, al menos:

- paquete importable desde `.venv`;
- configuración cargable;
- DuckDB inicializable y consultable;
- lectura/escritura Parquet en Data Lake temporal;
- Polars lazy scan y transformación de muestra;
- RAG exacto si está implementado, sin depender de descarga de modelo;
- Risk Engine rechaza cantidades/precios no positivos y límites excedidos;
- paper broker persiste y restaura balances/órdenes;
- modo `paper` activo y trading real deshabilitado;
- suite de tests con resumen real.

Si una prueba falla, diagnosticar y corregir; no declarar éxito parcial como instalación completa. Si no puede corregirse sin privilegios o autorización, explicar el bloqueo sin pedir instrucciones técnicas.

## Fase G — Entrega amigable

Crear/actualizar informe de instalación. Responder con:

1. Estado: completado / parcial / bloqueado.
2. Qué quedó instalado y verificado.
3. Qué no se instaló y por qué.
4. Si consume API externa o no.
5. Modo operativo actual (paper).
6. Cómo pedirle a Claude Code la próxima tarea en lenguaje natural.

No presentar LEAN, Kronos, Qlib, FinRL, dashboard o integración de broker como instalados si solo están preparados en la arquitectura.

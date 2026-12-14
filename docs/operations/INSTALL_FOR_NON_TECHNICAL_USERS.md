# Instalación autónoma para usuarios sin conocimientos técnicos

## Objetivo

FinancIA2 debe poder instalarse en el portátil del usuario usando Claude Code como operador técnico. El usuario no necesita saber Python, Git, PowerShell, bases de datos, GPU o dependencias. Solo debe aprobar acciones sensibles y elegir servicios que puedan tener coste.

## Qué necesita existir antes de empezar

- Claude Code instalado y con sesión iniciada. Claude Code es el asistente que realiza la instalación; FinancIA2 no puede instalarse a sí mismo si Claude Code todavía no está disponible.
- Carpeta de FinancIA2 abierta como proyecto en Claude Code.
- Conectividad a Internet para descargar paquetes Python, si el usuario autoriza la instalación.

Si Claude Code no está instalado, debe explicarse que es un requisito separado y solicitar autorización para instalarlo desde el canal oficial si el entorno y las herramientas permiten hacerlo. Nunca descargar instaladores desde sitios de terceros desconocidos.

## Experiencia esperada

El usuario pide: “Instala FinancIA2 en este computador”. Claude Code hace el inventario, comprueba compatibilidad, selecciona recursos, crea el entorno aislado, instala el núcleo, inicializa DuckDB, comprueba Polars/Parquet, ejecuta tests y presenta el resultado. No debe trasladar al usuario tareas de terminal.

El usuario solo interviene para aprobar:

- instalación o actualización de software del sistema;
- descargas grandes y modelos locales;
- llamadas externas que puedan transferir datos o generar coste;
- permisos administrativos, cambios de sistema, tareas programadas o servicios;
- uso de credenciales de broker y cambios de modo operativo.

## Perfiles de hardware

| Perfil | Guía de uso | Política |
|---|---|---|
| Mínimo | 8–16 GB RAM, CPU x64 moderna | Núcleo CPU, DuckDB/Polars moderados, paper trading; LLM local opcional o API autorizada. |
| Equilibrado | 16 GB RAM, 4–6 GB VRAM | Perfil de referencia; una inferencia a la vez, un backtest pesado, límites conservadores. |
| Recomendado | 32 GB RAM, 8 GB VRAM o más | Mayor concurrencia tras benchmark y control de memoria. |
| Alto | 64 GB RAM y GPU superior | Escalar mediante medición; no asumir que todo debe ejecutarse simultáneamente. |

La GPU no es requisito para ETL, DuckDB, backtesting clásico ni Risk Engine. Si no hay GPU compatible, esas funciones permanecen operativas.

## Flujo de instalación

1. Diagnóstico no destructivo.
2. Verificación de arquitectura x64, runtime y espacio libre.
3. Elección del perfil de recursos.
4. Autorización de descargas e instalación de dependencias.
5. Entorno Python aislado.
6. Instalación del núcleo y extras ligeros.
7. Configuración local y creación de DuckDB.
8. Smoke tests y pruebas automatizadas.
9. Informe de instalación.
10. Instalación opcional posterior de Ollama/modelos, VectorBT/LEAN/Qlib/Kronos/FinRL y conectores adicionales.

No se descargan por defecto modelos, históricos de diez años ni datasets grandes.

## Windows

Claude Code debe usar `scripts/install_windows.ps1`, que instala únicamente dependencias Python dentro de `.venv`, inicializa el entorno y corre verificaciones. El script no instala software global, no necesita administrador y no activa trading real. El usuario puede lanzarlo con doble clic en `INSTALAR_FINANCIA2.bat`. Si falta Python, pregunta antes de instalar Python 3.11 solo para el usuario actual con winget; con `-NonInteractive` nunca instala Python salvo que se pase `-AllowPythonInstall`.

Si Python 3.11/3.12 x64 no está disponible, Claude Code debe pedir autorización para instalarlo desde fuente confiable. No debe intentar cambiar ExecutionPolicy de manera permanente.

## Seguridad de datos y API keys

- No se necesitan claves de exchange para la instalación ni para datos públicos.
- Las claves nunca se guardan en `connections.json`, YAML, código, logs o Git.
- Los proveedores LLM externos requieren autorización de envío de prompts y aceptación de posibles costes/cuotas.
- Las credenciales para trading real no se solicitan durante el bootstrap.

## Resultado de instalación

El resultado solo se considera “completo” cuando se hayan ejecutado y aprobado las pruebas reales de instalación, almacenamiento y seguridad. En otro caso se informa “parcial” o “bloqueado”, detallando la causa. Claude Code mantiene `docs/operations/INSTALLATION_REPORT.md` y `data/runtime/installation_report.json`.

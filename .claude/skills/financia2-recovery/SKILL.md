---
name: financia2-recovery
description: Diagnostica y repara instalaciones, dependencias, datos, DuckDB, Data Lake, agentes o paper trading de FinancIA2 sin exigir conocimientos técnicos al usuario.
---

# Recuperación autónoma

1. Inspecciona el último `installation_report.json`, logs y estado Git.
2. Clasifica el problema: sistema operativo, runtime, Python/venv, dependencia, configuración, disco/RAM, proveedor, DuckDB, Parquet, RAG, agente, riesgo o paper broker.
3. Reproduce el error en el ámbito más pequeño posible.
4. Antes de migrar o tocar datos existentes, crea backup verificable y confirma integridad.
5. Corrige dentro del proyecto y del alcance autorizado. No reinstales todo como primer recurso.
6. Si un proveedor externo falla, activa fallback local/offline o desactiva esa integración sin afectar el núcleo.
7. Si hay falta de espacio, no borres históricos ni modelos: solicita autorización para una estrategia de almacenamiento alternativa.
8. Ejecuta tests de regresión y smoke tests relevantes.
9. Registra causa raíz, cambio, pruebas y riesgos residuales.
10. Entrega un resumen sencillo. Nunca ocultes un fallo ni declares reparación sin verificación.

Prohibido resetear la base, eliminar el Data Lake, borrar `.env`, quitar credenciales o ejecutar comandos destructivos sin autorización explícita y backup comprobado.

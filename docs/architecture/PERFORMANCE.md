# Rendimiento: perfilado y aceleración

**Regla:** solo se acelera lo que se ha medido, y los resultados deben ser **idénticos bit a bit**
a los del código original. Un backtest "más rápido pero ligeramente distinto" cambiaría señales ya
validadas sin que nadie lo note.

## Cómo medir

```
python scripts/perf/profile_pipeline.py --bars 8000 --json resultado.json     # tiempos por etapa
python scripts/perf/profile_pipeline.py --cprofile                            # funciones más costosas
python scripts/perf/profile_pipeline.py --sin-sklearn                         # instalación por defecto
```

Datos sintéticos deterministas (sin red). La descarga de velas no se mide: depende de la red.

## Dónde se iba el tiempo (antes)

Una señal con 8000 velas diarias tardaba ~9,6 s. El 85 % no era backtest ni Polars, sino dos
familias de estrategias ML que el walk-forward **siempre** calcula, porque el Sharpe deflactado
cuenta todas las estrategias registradas como pruebas (no se puede omitir sin bajar el listón):

| Etapa (8000 velas) | Antes | Causa |
|---|---|---|
| `ml_gbm` (scikit-learn, ~250 reajustes) | 5,8 s | sklearn retiene el GIL; ajustes independientes |
| `hmm_regime` (Baum-Welch) | 3,0 s | recursiones forward/backward en Python puro |
| Riesgo bootstrap + MCMC | ~1,3 s | ya vectorizado con NumPy |
| 9 familias de reglas (Polars) | < 0,1 s | ya nativo (Rust) |
| Estudio de 4 universos | 72 s | reconstruía todo el registro 4 veces por símbolo |

## Qué se cambió

1. **Registro compartido** (`walk_forward.build_registry`): el estudio construye el registro de
   candidatas una vez por símbolo y lo reutiliza en los 4 universos. La señal en vivo reutiliza el
   sesgo ya calculado de la estrategia elegida.
2. **HMM con Numba** (`quant/accel.py`, `ml/models.py`): gemelos compilados de las recursiones
   forward/backward (K = 2 y 3), mismas operaciones en el mismo orden, sin `fastmath`. Numba es
   opcional (extra `speed`); sin él se usa el código Python original. `FINANCIA2_DISABLE_NUMBA=1`
   lo desactiva. K > 3 conserva el núcleo Python porque `sum()` de Python ≥ 3.12 es compensado.
3. **GBM en procesos** (`quant/parallel.py`): los reajustes se reparten en un pool `spawn` (el único
   de Windows), con un hilo OpenMP por proceso. Los hilos no sirven (medido: 2 hilos 1,4× *más
   lento* por el GIL). Activo solo en la CLI (`senales`, `estudio`), que está protegida por
   `__main__`; en scripts propios se activa con `parallel.enable()` o `FINANCIA2_WORKERS`.
   Por defecto `min(4, núcleos/2)` procesos; `FINANCIA2_WORKERS=1` lo desactiva. Ante cualquier
   fallo del pool se sigue en secuencial con el mismo resultado.

## Resultados (contenedor Linux de 4 vCPU, 2 procesos; mediana de 3)

| Etapa | 2500 velas antes → después | 8000 velas antes → después |
|---|---|---|
| Señal completa (con extra `ml`) | 2,9 s → 1,6 s (1,9×) | 9,6 s → 4,7 s (2,0×) |
| Señal completa (instalación por defecto, sin sklearn) | — | 4,1 s → 2,1 s (2,0×) |
| Estudio 4 universos, 2 símbolos | 17,8 s → 1,8 s (9,9×) | 72 s → 7,5 s (9,6×) |
| `hmm_regime` (2 candidatas) | 0,79 s → 0,19 s | 3,0 s → 0,70 s (4,2×) |
| `ml_gbm` (2 candidatas) | 1,43 s → 0,59 s | 5,8 s → 2,5 s (2,3×) |

JSON completos en `docs/architecture/benchmarks/`. En el i7-11800H (8 núcleos) la CLI usa 4
procesos, por lo que `ml_gbm` debería bajar algo más; la primera ejecución tras instalar compila
los núcleos Numba (~2 s, una sola vez: quedan en caché en `__pycache__`).

## Equivalencia

- `tests/test_accel_equivalence.py`: núcleos compilados = Python bit a bit; HMM con y sin Numba;
  pool = secuencial (logística y GBM); registro compartido = recalculado; estudio idéntico.
- Verificación puntual contra la rama original (PR 4): 92 salidas (informe de señal completo,
  estudio completo y sesgo de cada candidata con 1600 y 3000 velas) idénticas con aceleración, sin
  Numba y sin pool.

## Qué NO se hizo y por qué

- **Reescribir en C++/Rust:** el núcleo tabular ya es nativo (Polars en Rust, DuckDB en C++). Lo
  lento era scikit-learn y bucles Python concretos; una extensión compilada complicaría el
  instalador de doble clic (compilador o wheels propios) sin ganancia frente a Numba.
- **GPU (JAX/CuPy) en la RTX 3060:** el bootstrap (2000 × 3000) cabe en caché de CPU y tarda
  ~0,3 s; en GPU dominaría la transferencia, exigiría CUDA (cientos de MB) y su generador
  aleatorio no reproduce el de NumPy, así que los resultados dejarían de ser idénticos.
- **Bootstrap/MCMC con Numba:** ~1 s en total; reproducir exactamente la suma por pares de NumPy y
  el flujo del generador aleatorio no compensa el riesgo. Candidato futuro si crece `n_boot`.

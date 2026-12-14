from __future__ import annotations

import shutil
from importlib.util import find_spec
from pathlib import Path

import typer
from dotenv import load_dotenv
from rich import print

from financia2.config import PROJECT_ROOT, load_settings
from financia2.ops.limits import apply_thread_limits

# Antes de importar Polars/NumPy (Polars fija su pool de hilos al importarse). FINANCIA2_THREADS
# puede venir de .env, por eso se carga primero.
load_dotenv(PROJECT_ROOT / ".env")
apply_thread_limits(PROJECT_ROOT)

from financia2.ops.cli_market import market_app  # noqa: E402
from financia2.ops.cli_trading import broker_app, risk_app  # noqa: E402
from financia2.storage.duckdb_store import DuckDBStore  # noqa: E402

app = typer.Typer(help="FinancIA2 — Quantitative Research & Paper Trading")
app.add_typer(market_app, name="market", help="Datos de mercado en JSON compacto para el agente (solo lectura)")
app.add_typer(broker_app, name="broker", help="Broker paper/testnet del agente: status, order, close-all")
app.add_typer(risk_app, name="risk", help="Control de riesgo del agente: check, log-trade, journal, pausar")


@app.command("init-db")
def init_db() -> None:
    settings = load_settings()
    storage = settings["storage"]
    store = DuckDBStore(storage["duckdb_path"], settings["storage"]["duckdb_memory_limit"],
                        settings["storage"]["duckdb_threads"])
    store.close()
    print(f"[green]DuckDB initialized:[/green] {storage['duckdb_path']}")


@app.command()
def doctor() -> None:
    settings = load_settings()
    print("[bold]FinancIA2 system check[/bold]")
    print(f"Project: {settings['project']['name']}")
    print(f"Mode: {settings['trading']['mode']} (real={settings['trading']['real_trading_enabled']})")
    for package in ("duckdb", "polars", "numpy", "numba", "sklearn", "ccxt", "yfinance", "langgraph", "vectorbt"):
        available = find_spec(package) is not None
        print(f"{'[green]OK[/green]' if available else '[yellow]OPTIONAL/MISSING[/yellow]'} {package}")
    data_root = Path(settings["storage"]["root"])
    data_root.mkdir(parents=True, exist_ok=True)
    total, used, free = shutil.disk_usage(data_root)
    print(f"Disk free at data root: {free / (1024**3):.1f} GiB")
    from financia2.quant import accel, parallel

    print(f"Acceleration: {accel.backend()}; research process pool: {parallel.configured_workers()} worker(s)")
    print("[yellow]No API keys are tested and no trading connection is opened.[/yellow]")


@app.command("validate-config")
def validate_config() -> None:
    settings = load_settings()
    if settings["trading"]["mode"] != "paper" or settings["trading"]["real_trading_enabled"]:
        raise typer.BadParameter("Bootstrap only supports paper mode")
    if settings["storage"]["duckdb_threads"] > 8:
        raise typer.BadParameter("DuckDB thread count exceeds the conservative hardware profile")
    print("[green]Configuration valid for paper-only bootstrap.[/green]")


def _print_signal(report: dict) -> None:
    from rich.markup import escape
    from rich.table import Table

    v = report["validation"]
    color = {"COMPRAR": "green", "VENDER": "red", "MANTENER": "cyan"}.get(report["action"], "white")
    print(f"\n[bold]{report['symbol']}[/bold] ({report['timeframe']}, vela {report['bar_timestamp']})")
    print(f"  Señal: [bold {color}]{report['action']}[/bold {color}]  ·  {report['direction']}"
          f"  ·  [bold]{report['status']}[/bold]")
    print(f"  Estrategia: {report['strategy_label']} {escape('[' + report['strategy'] + ']')}")
    print(f"  Cierre: {report['close']}  ·  Stop sugerido (2 ATR): {report['stop_price']}"
          f"  ·  Tamaño sugerido: {report['suggested_fraction']:.1%} del capital")
    if report.get("target_exposure") is not None:
        print(f"  Exposición objetivo de la estrategia: {report['target_exposure']:.0%}"
              f" (antes {report.get('previous_exposure', 0):.0%})")
    table = Table("Métrica", "Estrategia OOS", "Comprar y mantener OOS", "Estrategia holdout", "B&H holdout")
    for key, label, fmt in (("total_return", "Retorno total", "{:.1%}"), ("cagr", "CAGR", "{:.1%}"),
                            ("sharpe", "Sharpe", "{:.2f}"), ("max_drawdown", "Caída máxima", "{:.1%}"),
                            ("exposure", "Tiempo invertido", "{:.0%}"), ("trades", "Operaciones", "{}")):
        cells = [v[s].get(key) for s in ("oos", "oos_benchmark", "holdout", "holdout_benchmark")]
        table.add_row(label, *("—" if c is None else fmt.format(c) for c in cells))
    print(table)
    psr = v["oos"].get("psr")
    dsr = v.get("deflated_sharpe_oos")
    print(f"  PSR OOS: {'—' if psr is None else f'{psr:.2f}'}  ·  Sharpe deflactado ({v['n_trials']} pruebas, "
          f"{v.get('effective_trials', '?')} efectivas): {'—' if dsr is None else f'{dsr:.2f}'}")
    for failure in v["failures"]:
        print(f"  [yellow]• No validada: {failure}[/yellow]")
    _print_jury(report.get("jury"))


_STANCE_ES = {"A_FAVOR": "[green]a favor[/green]", "EN_CONTRA": "[red]en contra[/red]",
              "ABSTENCION": "[dim]se abstiene[/dim]"}


def _print_jury(jury: dict | None) -> None:
    from rich.markup import escape

    if not isinstance(jury, dict):
        return
    color = {"APRUEBA": "green", "REDUCE": "yellow"}.get(jury.get("verdict"), "red")
    if jury.get("verdict") == "NO_APLICA":
        color = "cyan"
    how = "con IA (Claude)" if jury.get("backend") == "claude" else "por reglas, sin IA"
    print(f"  Jurado ({how}): [bold {color}]{jury.get('verdict')}[/bold {color}]"
          f" · {escape(str(jury.get('verdict_text', '')))}")
    if jury.get("applies"):
        print(f"  Tamaño tras el jurado: {jury.get('fraction_before_jury', 0):.1%} → "
              f"{jury.get('fraction_after_jury', 0):.1%} del capital")
    for vote in jury.get("votes") or []:
        print(f"    · {escape(str(vote.get('title')))}: {_STANCE_ES.get(vote.get('stance'), vote.get('stance'))} "
              f"({vote.get('confidence', 0):.0%}) — {escape(str(vote.get('rationale', '')))}")
    ctx = jury.get("context") or {}
    print(f"  [dim]Contexto del jurado: {ctx.get('total_tokens')} tokens "
          f"(máx. {ctx.get('max_tokens_per_juror')} por jurado)[/dim]")
    if jury.get("note"):
        print(f"  [dim]{escape(jury['note'])}[/dim]")


SYMBOLS_HELP = "Ej.: BTC/USDT SPY. Vacío = FINANCIA2_SIMBOLOS o la watchlist de settings.yaml"


@app.command("senales")
def senales(
    symbols: list[str] = typer.Argument(None, help=SYMBOLS_HELP, envvar="FINANCIA2_SIMBOLOS"),
    timeframe: str = typer.Option("1d", help="Temporalidad de las velas"),
    bars: int = typer.Option(8000, help="Velas de historia a descargar (más historia = validación más fiable)"),
    csv: Path = typer.Option(None, help="Usar un CSV OHLCV local en vez de descargar (un solo símbolo)"),
    exchange: str = typer.Option(None, help="Exchange CCXT para cripto (por defecto el de settings.yaml)",
                                 envvar="FINANCIA2_EXCHANGE"),
    fuente: str = typer.Option("descarga", help="'descarga' (Internet) o 'lake' (solo datos ya ingeridos)"),
    guardar: bool = typer.Option(True, help="Guardar en DuckDB y en el Data Lake"),
    as_json: bool = typer.Option(False, "--json", help="Imprimir el informe completo en JSON"),
) -> None:
    """Genera señales COMPRAR/VENDER validadas con walk-forward (solo modo paper)."""
    from financia2.quant import parallel

    parallel.enable()  # CLI entry point is guarded by __main__: safe for spawn workers
    import json

    from financia2 import jobs

    settings = load_settings()
    jobs.apply_exchange(settings, exchange)
    symbols = jobs.resolve_symbols(symbols, settings)

    def show(report: dict) -> None:
        if as_json:
            print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
        else:
            _print_signal(report)

    try:
        result = jobs.run_signals(settings, symbols, timeframe=timeframe, bars=bars, source=fuente, csv=csv,
                                  save=guardar, on_report=show, log=lambda m: print(f"[red]{m}[/red]"))
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    print("\n[yellow]Modo paper: estas señales no envían órdenes. Rentabilidad pasada no garantiza "
          "rentabilidad futura.[/yellow]")
    if result.failed:
        raise typer.Exit(code=1)


@app.command("ingesta")
def ingesta(
    symbols: list[str] = typer.Argument(None, help=SYMBOLS_HELP, envvar="FINANCIA2_SIMBOLOS"),
    timeframe: str = typer.Option("1d", help="Temporalidad de las velas"),
    bars: int = typer.Option(2500, help="Velas de historia a descargar"),
    exchange: str = typer.Option(None, help="Exchange CCXT para cripto", envvar="FINANCIA2_EXCHANGE"),
    csv: Path = typer.Option(None, help="Importar un CSV OHLCV local en vez de descargar (un solo símbolo)"),
    venue: str = typer.Option("local", help="Nombre de la fuente para datos importados con --csv"),
) -> None:
    """Descarga datos públicos al Data Lake (Bronze NDJSON + Silver Parquet). No abre DuckDB."""
    from financia2 import jobs

    settings = load_settings()
    jobs.apply_exchange(settings, exchange)
    try:
        result = jobs.run_ingest(settings, jobs.resolve_symbols(symbols, settings), timeframe=timeframe,
                                 bars=bars, csv=csv, venue=venue)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if result.failed:
        raise typer.Exit(code=1)


@app.command("ciclo")
def ciclo(
    tarea: str = typer.Argument(..., help="ingesta | senales"),
    symbols: list[str] = typer.Argument(None, help=SYMBOLS_HELP, envvar="FINANCIA2_SIMBOLOS"),
    cada_minutos: float = typer.Option(360, help="Minutos entre ejecuciones", envvar="FINANCIA2_INTERVALO_MINUTOS"),
    una_vez: bool = typer.Option(False, help="Ejecutar una sola vez y salir"),
    timeframe: str = typer.Option("1d", help="Temporalidad de las velas"),
    bars: int = typer.Option(2500, help="Velas de historia (solo ingesta)"),
    exchange: str = typer.Option(None, help="Exchange CCXT para cripto", envvar="FINANCIA2_EXCHANGE"),
    salida_dashboard: Path = typer.Option(None, help="HTML del dashboard (senales). Por defecto data/runtime"),
) -> None:
    """Ejecuta la ingesta o las señales de forma periódica (servicio de contenedor). Solo modo paper.

    'senales' lee únicamente el Data Lake, por lo que funciona sin conexión a Internet."""
    from financia2 import jobs

    if tarea not in jobs.TASKS:
        raise typer.BadParameter(f"tarea debe ser una de: {', '.join(jobs.TASKS)}")
    settings = load_settings()
    if settings["trading"]["mode"] != "paper" or settings["trading"]["real_trading_enabled"]:
        raise typer.BadParameter("El ciclo programado solo funciona en modo paper")
    jobs.apply_exchange(settings, exchange)
    symbols = jobs.resolve_symbols(symbols, settings)
    target = salida_dashboard or Path(settings["storage"]["runtime_root"]) / "dashboard.html"

    def work() -> jobs.JobResult:
        if tarea == "ingesta":
            return jobs.run_ingest(settings, symbols, timeframe=timeframe, bars=bars)
        result = jobs.run_signals(settings, symbols, timeframe=timeframe, source="lake",
                                  on_report=lambda r: print(f"{r['symbol']}: {r['action']} ({r['status']})"))
        try:  # render even when some symbols failed: the others are still worth showing
            path, count = jobs.render_dashboard(settings, target)
            print(f"Dashboard actualizado: {path} ({count} señales)")
        except Exception as exc:
            result.errors.append(f"dashboard: {exc}")
        return result

    print(f"[bold]Ciclo {tarea}[/bold]: {' '.join(symbols)} · cada {cada_minutos:g} min · modo paper")
    last = jobs.run_cycle(tarea, work, beat=jobs.heartbeat_path(settings, tarea),
                          interval_minutes=cada_minutos, once=una_vez)
    if una_vez and last.failed:
        raise typer.Exit(code=1)


@app.command("ciclo-estado")
def ciclo_estado(tarea: str = typer.Argument(..., help="ingesta | senales")) -> None:
    """Healthcheck: sale con código 1 si el último ciclo falló, está atrasado o colgado."""
    from financia2 import jobs

    if tarea not in jobs.TASKS:
        raise typer.BadParameter(f"tarea debe ser una de: {', '.join(jobs.TASKS)}")
    healthy, message = jobs.check_heartbeat(jobs.heartbeat_path(load_settings(), tarea))
    print(f"{tarea}: {message}")
    if not healthy:
        raise typer.Exit(code=1)


@app.command("servir-dashboard")
def servir_dashboard(
    directorio: Path = typer.Option(None, help="Carpeta con index.html (por defecto data/web)"),
    host: str = typer.Option("127.0.0.1", help="Interfaz de escucha. Fuera de un contenedor deja 127.0.0.1"),
    puerto: int = typer.Option(8050, help="Puerto HTTP"),
) -> None:
    """Sirve el dashboard estático (solo lectura, sin listados de carpetas)."""
    from financia2 import jobs

    folder = directorio or Path(load_settings()["storage"]["root"]) / "web"
    server = jobs.make_dashboard_server(folder, host, puerto)
    print(f"Dashboard en http://{'127.0.0.1' if host in {'0.0.0.0', '::'} else host}:{puerto}/ (Ctrl+C para salir)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


@app.command("estudio")
def estudio(
    datos: Path = typer.Option(..., help="Carpeta con un Parquet por símbolo y manifest.json (snapshot)"),
    salida: Path = typer.Option(Path("data/research/estudio"), help="Carpeta donde guardar JSON y Markdown"),
    max_velas: int = typer.Option(0, help="Usar solo las últimas N velas (0 = toda la historia)"),
) -> None:
    """Estudio de investigación: todas las familias de estrategias en todos los símbolos (solo lectura)."""
    from financia2.quant import parallel

    parallel.enable()
    import json

    import polars as pl

    from financia2.quant.backtest import CostModel
    from financia2.quant.study import run_study, study_markdown
    from financia2.signals import service

    settings = load_settings()
    research, trading = settings["research"], settings["trading"]
    manifest = json.loads((datos / "manifest.json").read_text(encoding="utf-8"))
    frames = {symbol: service.prepare_frame(pl.read_parquet(datos / meta["file"]), "1d")
              for symbol, meta in manifest.items() if isinstance(meta, dict) and "file" in meta}
    if not frames:
        raise typer.BadParameter(f"No hay datos utilizables en {datos}")

    def asset_class(symbol: str) -> str:
        return service.asset_class_for(symbol, settings)

    study = run_study(
        frames, asset_class_of=asset_class,
        bars_per_year_of=lambda symbol: service.bars_per_year_for(asset_class(symbol), settings),
        costs=CostModel(float(trading.get("fees_bps", 10.0)), float(trading.get("slippage_bps", 5.0))),
        train_bars=int(research.get("walk_forward_train_bars", 1000)),
        test_bars=int(research.get("walk_forward_test_bars", 126)),
        holdout_fraction=float(research.get("final_test_fraction", 0.15)),
        max_bars=max_velas or None,
    )
    salida.mkdir(parents=True, exist_ok=True)
    suffix = f"_{max_velas}" if max_velas else "_completo"
    (salida / f"estudio{suffix}.json").write_text(json.dumps(study, indent=2, ensure_ascii=False, default=str),
                                                 encoding="utf-8")
    markdown = study_markdown(study)
    (salida / f"estudio{suffix}.md").write_text(markdown, encoding="utf-8")
    typer.echo(markdown)


@app.command("dashboard")
def dashboard(
    salida: Path = typer.Option(None, help="Archivo HTML de salida (por defecto data/runtime/dashboard.html)"),
    abrir: bool = typer.Option(True, help="Abrir el dashboard en el navegador"),
) -> None:
    """Genera el dashboard local (HTML estático: sin servidor ni puertos abiertos)."""
    import webbrowser

    from financia2 import jobs

    settings = load_settings()
    target = Path(salida) if salida else Path(settings["storage"]["runtime_root"]) / "dashboard.html"
    target, count = jobs.render_dashboard(settings, target)
    print(f"[green]Dashboard generado:[/green] {target} ({count} señales)")
    if not count:
        print("[yellow]Aún no hay señales. Ejecuta primero: financia2 senales[/yellow]")
    if abrir:
        webbrowser.open(target.resolve().as_uri())


@app.command("show-layout")
def show_layout() -> None:
    settings = load_settings()
    print({key: value for key, value in settings["storage"].items()})


if __name__ == "__main__":
    app()

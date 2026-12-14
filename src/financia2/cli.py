from __future__ import annotations

import shutil
from importlib.util import find_spec
from pathlib import Path

import typer
from rich import print

from financia2.config import load_settings
from financia2.storage.duckdb_store import DuckDBStore

app = typer.Typer(help="FinancIA2 — Quantitative Research & Paper Trading")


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


@app.command("senales")
def senales(
    symbols: list[str] = typer.Argument(None, help="Ej.: BTC/USDT SPY. Vacío = watchlist de settings.yaml"),
    timeframe: str = typer.Option("1d", help="Temporalidad de las velas"),
    bars: int = typer.Option(8000, help="Velas de historia a descargar (más historia = validación más fiable)"),
    csv: Path = typer.Option(None, help="Usar un CSV OHLCV local en vez de descargar (un solo símbolo)"),
    exchange: str = typer.Option(None, help="Exchange CCXT para cripto (por defecto el de settings.yaml)"),
    guardar: bool = typer.Option(True, help="Guardar en DuckDB y en el Data Lake"),
    as_json: bool = typer.Option(False, "--json", help="Imprimir el informe completo en JSON"),
) -> None:
    """Genera señales COMPRAR/VENDER validadas con walk-forward (solo modo paper)."""
    from financia2.quant import parallel

    parallel.enable()  # CLI entry point is guarded by __main__: safe for spawn workers
    import json

    import polars as pl

    from financia2.data.lake import MedallionLake
    from financia2.signals import service

    settings = load_settings()
    md = settings["market_data"]
    if exchange:
        md["default_crypto_exchange"] = exchange
    symbols = symbols or (md.get("crypto_watchlist", [])[:2] + md.get("etf_watchlist", [])[:1])
    if csv and len(symbols) != 1:
        raise typer.BadParameter("--csv requiere exactamente un símbolo")
    store = lake = None
    if guardar:
        storage = settings["storage"]
        store = DuckDBStore(storage["duckdb_path"], storage["duckdb_memory_limit"], storage["duckdb_threads"])
        lake = MedallionLake(storage["lake_root"])
    errors = 0
    references: dict[str, pl.DataFrame | None] = {}
    try:
        for symbol in symbols:
            asset_class = service.asset_class_for(symbol, settings)
            try:
                if csv:
                    raw = pl.read_csv(csv, try_parse_dates=True)
                    raw = raw.with_columns(pl.col("timestamp").dt.replace_time_zone("UTC")
                                           if raw.schema["timestamp"] == pl.Datetime else pl.col("timestamp"))
                    source, venue = "csv", "local"
                else:
                    raw, source, venue = service.fetch_market_data(
                        symbol, asset_class=asset_class, timeframe=timeframe, settings=settings, bars=bars)
                clean = service.prepare_frame(raw, timeframe)
                reference = None
                ref_symbol = service.reference_symbol_for(symbol, asset_class)
                if ref_symbol == symbol:
                    reference = clean
                elif not csv:
                    if ref_symbol not in references:
                        try:
                            ref_raw, _, _ = service.fetch_market_data(
                                ref_symbol, asset_class=service.asset_class_for(ref_symbol, settings),
                                timeframe=timeframe, settings=settings, bars=bars)
                            references[ref_symbol] = service.prepare_frame(ref_raw, timeframe)
                        except Exception as exc:  # the signal still works without the risk-off filter
                            print(f"[yellow]Sin mercado de referencia {ref_symbol}: {exc}[/yellow]")
                            references[ref_symbol] = None
                    reference = references[ref_symbol]
                report = service.build_signal(clean, symbol=symbol, asset_class=asset_class,
                                              timeframe=timeframe, settings=settings, reference=reference)
                if store and lake:
                    service.ingest(raw, clean, lake, symbol=symbol, asset_class=asset_class,
                                   timeframe=timeframe, source=source, venue=venue)
                    service.persist_signal(report, store, lake)
                if as_json:
                    print(json.dumps(report.data, indent=2, ensure_ascii=False, default=str))
                else:
                    _print_signal(report.data)
            except Exception as exc:  # one bad symbol must not hide the others
                errors += 1
                print(f"[red]{symbol}: {exc}[/red]")
    finally:
        if store:
            store.close()
    print("\n[yellow]Modo paper: estas señales no envían órdenes. Rentabilidad pasada no garantiza "
          "rentabilidad futura.[/yellow]")
    if errors:
        raise typer.Exit(code=1)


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

    from financia2.dashboard.data import load_dashboard_data
    from financia2.dashboard.render import render_html

    settings = load_settings()
    storage = settings["storage"]
    store = DuckDBStore(storage["duckdb_path"], storage["duckdb_memory_limit"], storage["duckdb_threads"])
    try:
        data = load_dashboard_data(store, account_id=settings["trading"].get("default_account", "primary-paper"))
    finally:
        store.close()
    target = Path(salida) if salida else Path(storage["runtime_root"]) / "dashboard.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_html(data), encoding="utf-8")
    print(f"[green]Dashboard generado:[/green] {target} ({len(data['signals'])} señales)")
    if not data["signals"]:
        print("[yellow]Aún no hay señales. Ejecuta primero: financia2 senales[/yellow]")
    if abrir:
        webbrowser.open(target.resolve().as_uri())


@app.command("show-layout")
def show_layout() -> None:
    settings = load_settings()
    print({key: value for key, value in settings["storage"].items()})


if __name__ == "__main__":
    app()

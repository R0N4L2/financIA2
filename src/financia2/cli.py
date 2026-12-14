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
    for package in ("duckdb", "polars", "numpy", "ccxt", "yfinance", "langgraph", "vectorbt"):
        available = find_spec(package) is not None
        print(f"{'[green]OK[/green]' if available else '[yellow]OPTIONAL/MISSING[/yellow]'} {package}")
    data_root = Path(settings["storage"]["root"])
    data_root.mkdir(parents=True, exist_ok=True)
    total, used, free = shutil.disk_usage(data_root)
    print(f"Disk free at data root: {free / (1024**3):.1f} GiB")
    print("[yellow]No API keys are tested and no trading connection is opened.[/yellow]")


@app.command("validate-config")
def validate_config() -> None:
    settings = load_settings()
    if settings["trading"]["mode"] != "paper" or settings["trading"]["real_trading_enabled"]:
        raise typer.BadParameter("Bootstrap only supports paper mode")
    if settings["storage"]["duckdb_threads"] > 8:
        raise typer.BadParameter("DuckDB thread count exceeds the conservative hardware profile")
    print("[green]Configuration valid for paper-only bootstrap.[/green]")


@app.command("show-layout")
def show_layout() -> None:
    settings = load_settings()
    print({key: value for key, value in settings["storage"].items()})


if __name__ == "__main__":
    app()

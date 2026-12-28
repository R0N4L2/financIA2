"""Carteras de la app: simuladas (ledger paper), de broker paper/testnet y anotadas a mano.

- Las simuladas salen de ``trading.paper_orders``/``paper_balances``: coste medio con comisiones.
- Las manuales las escribe el usuario (activo, cantidad y precio medio): no hay claves ni conexión.
- El dinero simulado y el anotado nunca se suman entre sí: son totales distintos.

USD, USDT y USDC se valoran 1:1. Un activo sin precio o sin coste deja el resultado en ``None``
(la app muestra "—"), nunca en cero.
"""

from __future__ import annotations

import json
import math
import shutil
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, date, datetime
from typing import Any

from financia2.ops.brokers.base import AccountSnapshot, normalize_symbol
from financia2.ops.output import ToolError
from financia2.storage.duckdb_store import DuckDBStore

CASH = {"USD", "USDT", "USDC"}
MARKETS = ("crypto", "us", "cash")
MIGRATION = "0004_desktop_wallets"
EPS = 1e-9
MAX_HOLDINGS = 100
SIMULATED_NAMES = {"agent-crypto": "Simulador cripto", "agent-us": "Simulador acciones EE. UU.",
                   "primary-paper": "Simulador principal"}
BROKER_NAMES = {"alpaca_paper": "Alpaca (cuenta de práctica)", "ccxt_testnet": "Exchange cripto (red de pruebas)"}
# Total al que pertenece cada tipo de cartera.
GROUP = {"simulada": "simulado", "broker": "simulado", "manual": "propio"}

SCHEMA = [
    "CREATE SCHEMA IF NOT EXISTS portfolio",
    """CREATE TABLE IF NOT EXISTS portfolio.wallets (
        wallet_id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL, holdings_json JSON NOT NULL,
        archived BOOLEAN NOT NULL DEFAULT false, updated_at TIMESTAMPTZ DEFAULT current_timestamp)""",
    """CREATE TABLE IF NOT EXISTS portfolio.prices (
        market VARCHAR NOT NULL, asset VARCHAR NOT NULL, price DOUBLE NOT NULL, source VARCHAR,
        priced_at TIMESTAMPTZ NOT NULL, PRIMARY KEY(market, asset))""",
    """CREATE TABLE IF NOT EXISTS portfolio.broker_snapshots (
        backend VARCHAR PRIMARY KEY, snapshot_json JSON NOT NULL, taken_at TIMESTAMPTZ NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS portfolio.daily_pnl (
        wallet_id VARCHAR NOT NULL, day DATE NOT NULL, equity DOUBLE NOT NULL, pnl DOUBLE NOT NULL,
        PRIMARY KEY(wallet_id, day))""",
]


def ensure_schema(settings: Mapping[str, Any], open_store: Callable[[Mapping[str, Any]], DuckDBStore]) -> str | None:
    """Migración aditiva. Si la base ya existía, antes guarda una copia. Devuelve la ruta de la copia."""
    from pathlib import Path

    path = Path(settings["storage"]["duckdb_path"])
    existed = path.exists()
    store = open_store(settings)
    try:
        if store.fetchone("SELECT 1 FROM meta.schema_migrations WHERE version=?", [MIGRATION]):
            return None
    finally:
        store.close()
    backup = None
    if existed:
        backup = path.with_name(f"{path.stem}.antes-app-{datetime.now(UTC):%Y%m%dT%H%M%S}{path.suffix}")
        shutil.copy2(path, backup)
    store = open_store(settings)
    try:
        with store.transaction() as conn:
            for statement in SCHEMA:
                conn.execute(statement)
            conn.execute("INSERT OR IGNORE INTO meta.schema_migrations(version) VALUES (?)", [MIGRATION])
    finally:
        store.close()
    return str(backup) if backup else None


# --- carteras manuales ----------------------------------------------------------------------
def _positive(value: Any, label: str) -> float:
    try:
        number = float(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"{label} debe ser un número") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{label} debe ser mayor que cero")
    return number


def clean_holdings(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("Añade al menos un activo")
    if len(raw) > MAX_HOLDINGS:
        raise ValueError(f"Máximo {MAX_HOLDINGS} activos por cartera")
    out: list[dict[str, Any]] = []
    for item in raw:
        market = str(item.get("market") or "")
        asset = str(item.get("asset") or "").strip().upper()
        if market not in MARKETS:
            raise ValueError("Elige el tipo de activo")
        if market == "cash":
            if asset not in CASH:
                raise ValueError(f"El efectivo debe ser {', '.join(sorted(CASH))}")
        elif market == "crypto":
            asset = normalize_symbol("crypto", f"{asset.split('/')[0]}/USDT").split("/")[0]
        else:
            asset = normalize_symbol("us", asset)
        cost = item.get("avg_price")
        if any(h["market"] == market and h["asset"] == asset for h in out):
            raise ValueError(f"{asset} está repetido: júntalo en una sola línea")
        out.append({"market": market, "asset": asset, "qty": _positive(item.get("qty"), f"La cantidad de {asset}"),
                    "avg_price": 1.0 if market == "cash" else
                    None if cost in (None, "") else _positive(cost, f"El precio de compra de {asset}")})
    return out


def save_wallet(store: DuckDBStore, name: Any, holdings: Any, wallet_id: str | None = None) -> str:
    name = str(name or "").strip()
    if not 1 <= len(name) <= 60:
        raise ValueError("Escribe un nombre de hasta 60 caracteres")
    payload = json.dumps(clean_holdings(holdings))
    if wallet_id:
        if not store.fetchone("SELECT 1 FROM portfolio.wallets WHERE wallet_id=? AND NOT archived", [wallet_id]):
            raise ValueError("Esa cartera ya no existe")
        store.execute("UPDATE portfolio.wallets SET name=?, holdings_json=?, updated_at=now() WHERE wallet_id=?",
                      [name, payload, wallet_id])
        return wallet_id
    wallet_id = f"manual-{uuid.uuid4().hex[:12]}"
    store.execute("INSERT INTO portfolio.wallets(wallet_id, name, holdings_json) VALUES (?, ?, ?)",
                  [wallet_id, name, payload])
    return wallet_id


def archive_wallet(store: DuckDBStore, wallet_id: str) -> None:
    """Deja de mostrarla; los datos se conservan en la base."""
    store.execute("UPDATE portfolio.wallets SET archived=true, updated_at=now() WHERE wallet_id=?", [wallet_id])


# --- precios --------------------------------------------------------------------------------
Prices = dict[tuple[str, str], tuple[float, datetime]]


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def load_prices(store: DuckDBStore) -> Prices:
    """Último precio conocido: cotización guardada o cierre de la última señal, el más reciente."""
    prices: Prices = {}
    rows = [(m, a, p, t) for m, a, p, t in store.fetchall(
        "SELECT market, asset, price, priced_at FROM portfolio.prices")]
    for symbol, close, stamp in store.fetchall(
            """SELECT symbol, close, bar_timestamp FROM quant.signals WHERE close IS NOT NULL
               QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY bar_timestamp DESC) = 1"""):
        rows.append(("crypto" if "/" in symbol else "us", symbol.split("/")[0], close, stamp))
    for market, asset, price, stamp in rows:
        key, stamp = (market, asset), _utc(stamp)
        if price and math.isfinite(price) and price > 0 and (key not in prices or stamp > prices[key][1]):
            prices[key] = (float(price), stamp)
    return prices


def save_prices(store: DuckDBStore, quotes: Mapping[tuple[str, str], tuple[float, str]], now: datetime) -> None:
    for (market, asset), (price, source) in quotes.items():
        store.execute(
            """INSERT INTO portfolio.prices(market, asset, price, source, priced_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(market, asset) DO UPDATE SET price=excluded.price, source=excluded.source,
               priced_at=excluded.priced_at""", [market, asset, price, source, now])


def fetch_quotes(assets: Iterable[tuple[str, str]], settings: Mapping[str, Any],
                 ) -> tuple[dict[tuple[str, str], tuple[float, str]], list[str]]:
    """Cotizaciones públicas (sin claves). Un activo que falla no detiene a los demás. No abre DuckDB."""
    import os

    from financia2.ops import market as mk

    exchange_id = (os.environ.get("FINANCIA2_EXCHANGE", "").strip()
                   or settings.get("market_data", {}).get("default_crypto_exchange") or "binance")
    exchange, quotes, errors = None, {}, []
    for market, asset in sorted(set(assets)):
        try:
            if market == "crypto":
                exchange = exchange or mk._make_exchange(exchange_id)
                quote = mk.crypto_quote(f"{asset}/USDT", exchange_id=exchange_id, exchange=exchange)
            else:
                quote = mk.stock_quote(asset)
            price = quote.last or quote.reference_price("sell")
            if not price:
                raise ToolError("NO_PRICE", "sin precio")
            quotes[(market, asset)] = (float(price), quote.source)
        except (ToolError, ValueError) as exc:
            errors.append(f"{asset}: {exc}")
    return quotes, errors


# --- cálculo --------------------------------------------------------------------------------
def ledger_costs(orders: Iterable[tuple[str, str, float, float, float]]) -> dict[str, Any]:
    """Coste medio (comisiones incluidas) a partir de órdenes ``(symbol, side, qty, notional, fee)`` en orden."""
    qty: dict[str, float] = {}
    cost: dict[str, float] = {}
    realized = fees = net_flow = 0.0
    for symbol, side, amount, notional, fee in orders:
        base = symbol.split("/")[0]
        fees += fee
        held = qty.get(base, 0.0)
        if side == "buy":
            qty[base], cost[base] = held + amount, cost.get(base, 0.0) + notional + fee
            net_flow -= notional + fee
            continue
        proceeds = notional - fee
        net_flow += proceeds
        # Solo la parte comprada en el ledger tiene coste conocido.
        known = min(amount, held)
        if known > 0:
            part = cost[base] * known / held
            realized += proceeds * known / amount - part
            qty[base], cost[base] = held - known, cost[base] - part
    return {"qty": qty, "cost": cost, "realized": realized, "fees": fees, "net_flow": net_flow}


def _position(market: str, asset: str, qty: float, cost: float | None, prices: Prices) -> dict[str, Any]:
    price, stamp = prices.get((market, asset), (None, None))
    value = qty * price if price else None
    pnl = value - cost if value is not None and cost is not None else None
    return {"market": market, "asset": asset, "qty": qty, "price": price, "value": value, "cost": cost,
            "avg_price": cost / qty if cost is not None and qty else None, "pnl": pnl,
            "pnl_pct": pnl / cost if pnl is not None and cost else None,
            "priced_at": stamp.isoformat() if stamp else None}


def _total(values: Iterable[float | None]) -> float | None:
    values = list(values)
    return None if any(v is None for v in values) else float(sum(values))


def _wallet(wallet_id: str, name: str, kind: str, cash: float, positions: list[dict[str, Any]], *,
            realized: float | None, fees: float | None, orders: list[dict[str, Any]] | None = None,
            **extra: Any) -> dict[str, Any]:
    value = _total(p["value"] for p in positions)
    cost = _total(p["cost"] for p in positions)
    unrealized = _total(p["pnl"] for p in positions)
    pnl = None if unrealized is None else unrealized + (realized or 0.0)
    # Capital aportado: lo que habría hoy sin ganancias ni pérdidas.
    invested = None if cost is None else cash + cost - (realized or 0.0)
    return {"id": wallet_id, "name": name, "kind": kind, "group": GROUP[kind], "cash": cash,
            "positions": sorted(positions, key=lambda p: -(p["value"] or 0.0)),
            "equity": None if value is None else cash + value, "invested": invested, "pnl": pnl,
            "pnl_pct": pnl / invested if pnl is not None and invested else None,
            "realized": realized, "unrealized": unrealized, "fees": fees, "orders": orders or [], **extra}


def _simulated(store: DuckDBStore, prices: Prices, us_assets: set[str]) -> list[dict[str, Any]]:
    out = []
    accounts: dict[str, dict[str, float]] = {}
    for account, asset, quantity in store.fetchall(
            "SELECT account_id, asset, quantity FROM trading.paper_balances ORDER BY account_id, asset"):
        accounts.setdefault(account, {})[asset] = float(quantity)
    for account, balances in accounts.items():
        rows = store.fetchall(
            """SELECT symbol, side, quantity, notional, fee, fill_price, created_at FROM trading.paper_orders
               WHERE account_id=? AND status='FILLED_PAPER' ORDER BY created_at, order_id""", [account])
        ledger = ledger_costs(r[:5] for r in rows)
        positions = []
        for asset, qty in balances.items():
            if asset in CASH or qty <= EPS:
                continue
            market = "us" if account == "agent-us" or (account != "agent-crypto" and asset in us_assets) else "crypto"
            # Si hay más cantidad que la comprada en el ledger, su coste es desconocido.
            traced = abs(ledger["qty"].get(asset, 0.0) - qty) <= max(EPS, qty * 1e-6)
            positions.append(_position(market, asset, qty, ledger["cost"].get(asset) if traced else None, prices))
        orders = [{"at": _utc(r[6]).isoformat(), "symbol": r[0], "side": r[1], "qty": r[2], "notional": r[3],
                   "fee": r[4], "price": r[5]} for r in reversed(rows[-50:])]
        out.append(_wallet(account, SIMULATED_NAMES.get(account, account), "simulada",
                           sum(q for a, q in balances.items() if a in CASH), positions,
                           realized=ledger["realized"], fees=ledger["fees"], orders=orders))
    return out


def _manual(store: DuckDBStore, prices: Prices) -> list[dict[str, Any]]:
    out = []
    for wallet_id, name, raw in store.fetchall(
            "SELECT wallet_id, name, holdings_json FROM portfolio.wallets WHERE NOT archived ORDER BY name"):
        holdings = json.loads(raw)
        positions = [_position(h["market"], h["asset"], h["qty"],
                               None if h["avg_price"] is None else h["qty"] * h["avg_price"], prices)
                     for h in holdings if h["market"] != "cash"]
        out.append(_wallet(wallet_id, name, "manual", sum(h["qty"] for h in holdings if h["market"] == "cash"),
                           positions, realized=None, fees=None, holdings=holdings))
    return out


def save_broker_snapshot(store: DuckDBStore, market: str, snapshot: AccountSnapshot, now: datetime) -> None:
    payload = {"market": market, "cash": snapshot.cash, "positions": [
        {"asset": p.symbol.split("/")[0], "qty": p.qty, "value": p.market_value, "avg_price": p.avg_price}
        for p in snapshot.positions]}
    store.execute("""INSERT INTO portfolio.broker_snapshots(backend, snapshot_json, taken_at) VALUES (?, ?, ?)
                     ON CONFLICT(backend) DO UPDATE SET snapshot_json=excluded.snapshot_json,
                     taken_at=excluded.taken_at""", [snapshot.backend, json.dumps(payload), now])


def _brokers(store: DuckDBStore, active: set[str]) -> list[dict[str, Any]]:
    out = []
    for backend, raw, taken in store.fetchall(
            "SELECT backend, snapshot_json, taken_at FROM portfolio.broker_snapshots ORDER BY backend"):
        if backend not in active:
            continue
        data, stamp = json.loads(raw), _utc(taken)
        positions = []
        for p in data["positions"]:
            price = p["value"] / p["qty"] if p["value"] is not None and p["qty"] else None
            known: Prices = {(data["market"], p["asset"]): (price, stamp)} if price else {}
            cost = p["qty"] * p["avg_price"] if p["avg_price"] else None
            positions.append(_position(data["market"], p["asset"], p["qty"], cost, known))
        out.append(_wallet(backend, BROKER_NAMES.get(backend, backend), "broker", data["cash"], positions,
                           realized=None, fees=None, taken_at=stamp.isoformat()))
    return out


def load_wallets(store: DuckDBStore, settings: Mapping[str, Any], active_brokers: set[str] = frozenset(),
                 ) -> list[dict[str, Any]]:
    md = settings.get("market_data", {})
    us_assets = set(md.get("stock_watchlist", [])) | set(md.get("etf_watchlist", []))
    prices = load_prices(store)
    return _manual(store, prices) + _brokers(store, active_brokers) + _simulated(store, prices, us_assets)


def assets_of(wallets: Iterable[Mapping[str, Any]]) -> set[tuple[str, str]]:
    return {(p["market"], p["asset"]) for w in wallets if w["kind"] != "broker" for p in w["positions"]}


# --- evolución ------------------------------------------------------------------------------
def record_day(store: DuckDBStore, wallets: Iterable[Mapping[str, Any]], day: date) -> None:
    """Un punto por cartera y día (el último del día). Sin precio o coste no se guarda nada."""
    for w in wallets:
        if w["pnl"] is None or w["equity"] is None:
            continue
        store.execute("""INSERT INTO portfolio.daily_pnl(wallet_id, day, equity, pnl) VALUES (?, ?, ?, ?)
                         ON CONFLICT(wallet_id, day) DO UPDATE SET equity=excluded.equity, pnl=excluded.pnl""",
                      [w["id"], day, w["equity"], w["pnl"]])


def attach_history(store: DuckDBStore, wallets: list[dict[str, Any]]) -> None:
    curves: dict[str, list[list[Any]]] = {}
    for wallet_id, day, pnl in store.fetchall("SELECT wallet_id, day, pnl FROM portfolio.daily_pnl ORDER BY day"):
        curves.setdefault(wallet_id, []).append([day.isoformat(), pnl])
    for w in wallets:
        w["history"] = curves.get(w["id"], [])


def totals(wallets: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Totales separados: ``propio`` (carteras anotadas) y ``simulado``."""
    out: dict[str, dict[str, Any]] = {}
    for group in ("propio", "simulado"):
        members = [w for w in wallets if w["group"] == group]
        pnl, invested = _total(w["pnl"] for w in members), _total(w["invested"] for w in members)
        # Suma por día arrastrando el último valor conocido de cada cartera.
        days = sorted({d for w in members for d, _ in w.get("history", [])})
        last: dict[str, float] = {}
        curves = {w["id"]: dict(w.get("history", [])) for w in members}
        history = []
        for day in days:
            for wallet_id, curve in curves.items():
                if day in curve:
                    last[wallet_id] = curve[day]
            history.append([day, sum(last.values())])
        out[group] = {"count": len(members), "equity": _total(w["equity"] for w in members), "invested": invested,
                      "pnl": pnl, "pnl_pct": pnl / invested if pnl is not None and invested else None,
                      "history": history}
    return out

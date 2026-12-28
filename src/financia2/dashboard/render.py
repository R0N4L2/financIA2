"""Render the FinancIA2 dashboard as a single self-contained static HTML page.

Security model: every value coming from ``data`` is either formatted as a number by Python or passed
through :func:`html.escape` (``quote=True``) before reaching the output. CSS classes and colours are
chosen from fixed tables, never from data. The page loads nothing from the network and embeds no
JavaScript, so it can be opened as a local file.
"""

from __future__ import annotations

import html
import math
from collections.abc import Iterable, Mapping
from typing import Any

PAPER_BANNER = "Modo paper: no se envían órdenes reales. Rentabilidad pasada no garantiza rentabilidad futura."
DASH = "—"

_ACTION_CLASS = {"COMPRAR": "buy", "VENDER": "sell", "MANTENER": "hold", "NO OPERAR": "none"}
_ACTION_TEXT = {
    "COMPRAR": "La estrategia indica entrar: comprar en la apertura de la próxima vela.",
    "VENDER": "La estrategia indica salir: vender la posición en la apertura de la próxima vela.",
    "MANTENER": "Ya estaba dentro y la tendencia sigue alcista: conservar la posición.",
    "NO OPERAR": "Fuera del mercado y sin señal de entrada: por ahora no hay nada que hacer.",
}
_STATUS_TEXT = {
    "VALIDADA": "Pasó todos los criterios fuera de muestra y en el tramo final reservado (holdout).",
    "SOLO INFORMATIVA": "No hay evidencia suficiente fuera de muestra: no se sugiere invertir (tamaño 0 %).",
}
_METRIC_ROWS = (
    ("Retorno total", "total_return", "pct"),
    ("CAGR (anual)", "cagr", "pct"),
    ("Sharpe", "sharpe", "num"),
    ("Caída máxima", "max_drawdown", "pct"),
    ("Tiempo invertido", "exposure", "pct"),
    ("Operaciones", "trades", "int"),
    ("PSR (prob. Sharpe > 0)", "psr", "pct"),
)
_VERDICT_CLASS = {"APRUEBA": "ok", "REDUCE": "warn-pill", "RECHAZA": "sell", "VETO": "sell",
                  "SIN_QUORUM": "info", "NO_APLICA": "info"}
_STANCE_TEXT = {"A_FAVOR": "A favor", "EN_CONTRA": "En contra", "ABSTENCION": "Se abstiene"}
_STANCE_CLASS = {"A_FAVOR": "buy", "EN_CONTRA": "sell", "ABSTENCION": "none"}
_OUTCOME_TEXT = {"error": "falló; voto neutro", "timeout": "tardó demasiado; voto neutro",
                 "contexto_excedido": "contexto demasiado grande; voto neutro",
                 "respaldo_reglas": "la IA no respondió; se usaron reglas"}
_METRIC_COLUMNS = (
    ("oos", "Fuera de muestra"),
    ("oos_benchmark", "Comprar y mantener"),
    ("holdout", "Holdout"),
    ("holdout_benchmark", "Comprar y mantener (holdout)"),
)


# --------------------------------------------------------------------------- formatting helpers


def _e(value: Any) -> str:
    """Escape any value for HTML text or attribute context; ``None``/empty becomes a dash."""
    if value is None or value == "":
        return DASH
    return html.escape(str(value), quote=True)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    v = float(value)
    return v if math.isfinite(v) else None


def _es(text: str) -> str:
    """Swap '1,234.5' (Python) into Spanish '1.234,5'."""
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _fmt_num(value: Any, digits: int = 2) -> str:
    v = _number(value)
    return DASH if v is None else _es(f"{v:,.{digits}f}")


def _fmt_int(value: Any) -> str:
    v = _number(value)
    return DASH if v is None else _es(f"{round(v):,d}")


def _fmt_pct(value: Any, digits: int = 1, signed: bool = False) -> str:
    v = _number(value)
    if v is None:
        return DASH
    sign = "+" if signed else ""
    return _es(f"{v * 100:{sign},.{digits}f}") + " %"


def _fmt_price(value: Any) -> str:
    v = _number(value)
    if v is None:
        return DASH
    digits = 2 if abs(v) >= 1 else 6
    return _es(f"{v:,.{digits}f}")


def _fmt_ts(value: Any) -> str:
    """Compact, escaped timestamp: '2026-12-14T09:30:00+00:00' -> '2026-12-14 09:30'."""
    if value is None or value == "":
        return DASH
    text = str(value)
    if len(text) >= 16 and text[4:5] == "-" and text[10:11] in ("T", " "):
        text = text[:10] + " " + text[11:16]
        if text.endswith(" 00:00"):
            text = text[:10]
    return _e(text)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) else []


# --------------------------------------------------------------------------- equity chart


def _nice_step(span: float, target_ticks: int = 5) -> float:
    raw = span / max(target_ticks, 1)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if m * mag >= raw:
            return m * mag
    return 10 * mag


def _to_returns(values: list[Any], n: int) -> list[float | None]:
    nums = [_number(v) for v in values[:n]]
    base = next((v for v in nums if v is not None), None)
    if base is None or base <= 0:
        return [None] * n
    out = [None if v is None else v / base - 1 for v in nums]
    return out + [None] * (n - len(out))


def _path(points: list[float | None], x: Any, y: Any) -> str:
    parts: list[str] = []
    pen_down = False
    for i, v in enumerate(points):
        if v is None:
            pen_down = False
            continue
        parts.append(f"{'L' if pen_down else 'M'}{x(i):.1f},{y(v):.1f}")
        pen_down = True
    return " ".join(parts)


def render_equity_svg(equity: Any, symbol: str, uid: str) -> str:
    """Inline SVG line chart (strategy vs buy & hold, % return) or an empty-state message."""
    eq = _mapping(equity)
    dates = [str(d) for d in _list(eq.get("dates"))]
    strat_raw = _list(eq.get("strategy"))
    n = min(len(dates), len(strat_raw))
    if n < 2:
        return '<p class="empty chart-empty">Sin curva disponible para esta señal.</p>'
    strat = _to_returns(strat_raw, n)
    bench = _to_returns(_list(eq.get("benchmark")), n)
    values = [v for v in strat + bench if v is not None]
    if not values:
        return '<p class="empty chart-empty">Sin curva disponible para esta señal.</p>'

    width, height = 640, 260
    left, right, top, bottom = 56, 16, 16, 34
    pw, ph = width - left - right, height - top - bottom
    lo, hi = min(values + [0.0]), max(values + [0.0])
    if hi - lo < 1e-9:
        lo, hi = lo - 0.01, hi + 0.01
    step = _nice_step(hi - lo)
    lo = math.floor(lo / step) * step
    hi = math.ceil(hi / step) * step

    def x(i: float) -> float:
        return left + pw * i / (n - 1)

    def y(v: float) -> float:
        return top + ph * (1 - (v - lo) / (hi - lo))

    sym = _e(symbol)
    last_s = next((v for v in reversed(strat) if v is not None), None)
    last_b = next((v for v in reversed(bench) if v is not None), None)
    label = (f"Evolución de {sym}: estrategia {_fmt_pct(last_s, signed=True)} frente a comprar y mantener "
             f"{_fmt_pct(last_b, signed=True)} entre {_fmt_ts(dates[0])} y {_fmt_ts(dates[n - 1])}.")

    out: list[str] = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-labelledby="{uid}-t {uid}-d" '
        f'preserveAspectRatio="xMidYMid meet">',
        f'<title id="{uid}-t">Curva de capital de {sym}</title>',
        f'<desc id="{uid}-d">{label}</desc>',
    ]
    # Holdout shading + marker.
    holdout = eq.get("holdout_start")
    h_idx = None
    if holdout:
        h_idx = next((i for i in range(n) if dates[i] >= str(holdout)), None)
    if h_idx is not None:
        hx = x(h_idx)
        out.append(f'<rect class="holdout-bg" x="{hx:.1f}" y="{top}" width="{left + pw - hx:.1f}" height="{ph}"/>')
    # Grid + y labels.
    ticks = int(round((hi - lo) / step))
    for k in range(ticks + 1):
        v = lo + k * step
        cls = "zero" if abs(v) < step / 1000 else "grid"
        out.append(f'<line class="{cls}" x1="{left}" x2="{left + pw}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>')
        out.append(f'<text class="axis" x="{left - 6}" y="{y(v) + 4:.1f}" text-anchor="end">'
                   f'{_fmt_pct(v, digits=0)}</text>')
    # X labels: first and last date.
    out.append(f'<text class="axis" x="{left}" y="{height - 10}" text-anchor="start">{_fmt_ts(dates[0])}</text>')
    out.append(f'<text class="axis" x="{left + pw}" y="{height - 10}" text-anchor="end">'
               f'{_fmt_ts(dates[n - 1])}</text>')
    if h_idx is not None:
        hx = x(h_idx)
        out.append(f'<line class="holdout" x1="{hx:.1f}" x2="{hx:.1f}" y1="{top}" y2="{top + ph}"/>')
        anchor = "end" if hx > left + pw * 0.8 else "start"
        dx = -4 if anchor == "end" else 4
        out.append(f'<text class="holdout-label" x="{hx + dx:.1f}" y="{top + 12}" text-anchor="{anchor}">'
                   f'Holdout</text>')
    # Series: benchmark first (behind), strategy on top.
    bench_d = _path(bench, x, y)
    if bench_d:
        out.append(f'<path class="line bench" d="{bench_d}"/>')
    out.append(f'<path class="line strat" d="{_path(strat, x, y)}"/>')
    # Native hover tooltips: invisible column per point (sampled to keep the page light).
    stride = max(1, math.ceil(n / 160))
    col_w = pw / (n - 1) * stride
    for i in range(0, n, stride):
        tip = (f"{_fmt_ts(dates[i])} · Estrategia {_fmt_pct(strat[i], signed=True)} · "
               f"Comprar y mantener {_fmt_pct(bench[i], signed=True)}")
        out.append(f'<rect class="hit" x="{x(i) - col_w / 2:.1f}" y="{top}" width="{col_w:.1f}" height="{ph}">'
                   f'<title>{tip}</title></rect>')
    out.append("</svg>")
    legend = ('<div class="legend"><span><i class="key strat"></i>Estrategia</span>'
              '<span><i class="key bench"></i>Comprar y mantener</span>'
              + ('<span><i class="key holdout"></i>Holdout (tramo final reservado)</span>' if h_idx is not None else "")
              + "</div>")
    return legend + "".join(out)


# --------------------------------------------------------------------------- sections


def _metrics_table(validation: Mapping[str, Any]) -> str:
    cols = [(key, title, _mapping(validation.get(key))) for key, title in _METRIC_COLUMNS]
    head = "".join(f'<th scope="col">{_e(title)}</th>' for _, title, _ in cols)
    rows = []
    for label, key, kind in _METRIC_ROWS:
        cells = []
        for _, _, m in cols:
            v = m.get(key)
            text = _fmt_pct(v) if kind == "pct" else _fmt_int(v) if kind == "int" else _fmt_num(v)
            cells.append(f"<td>{text}</td>")
        rows.append(f'<tr><th scope="row">{_e(label)}</th>{"".join(cells)}</tr>')
    return (f'<div class="table-wrap"><table class="metrics"><thead><tr><th scope="col">Métrica</th>{head}</tr>'
            f'</thead><tbody>{"".join(rows)}</tbody></table></div>')


def _jury_section(jury: Mapping[str, Any], idx: int) -> str:
    """Veredicto del jurado de agentes de decisión (solo lectura, nunca lanza excepciones)."""
    verdict = str(jury.get("verdict") or "")
    v_cls = _VERDICT_CLASS.get(verdict, "info")
    votes = [v for v in _list(jury.get("votes")) if isinstance(v, Mapping)]
    stances = [str(v.get("stance") or "") for v in votes]
    n_for, n_against = stances.count("A_FAVOR"), stances.count("EN_CONTRA")
    n_abs = len(stances) - n_for - n_against
    tally = (f"{_fmt_int(n_for)} a favor · {_fmt_int(n_against)} en contra · "
             f"{_fmt_int(n_abs)} {'abstención' if n_abs == 1 else 'abstenciones'}")
    how = "con IA (Claude)" if str(jury.get("backend") or "") == "claude" else "por reglas (sin IA)"

    lines = [f'<p class="small">Votación {_e(how)}: {_e(tally)}.</p>']
    if jury.get("applies") is True:
        lines.append(f'<p class="small">Tamaño: {_fmt_pct(jury.get("fraction_before_jury"))} → '
                     f'{_fmt_pct(jury.get("fraction_after_jury"))} del capital.</p>')
    veto_by = jury.get("veto_by")
    if veto_by:
        title = next((v.get("title") for v in votes if v.get("juror") == veto_by and v.get("title")), veto_by)
        lines.append(f'<p class="small"><strong>Veto de:</strong> {_e(title)}.</p>')
    if jury.get("note"):
        lines.append(f'<p class="muted small">Nota: {_e(jury.get("note"))}</p>')

    if votes:
        rows = []
        for v in votes:
            stance = str(v.get("stance") or "")
            veto = ' <span class="muted">(veto)</span>' if v.get("veto_right") is True else ""
            outcome = _OUTCOME_TEXT.get(str(v.get("outcome") or ""))
            extra = f' <span class="muted small">({_e(outcome)})</span>' if outcome else ""
            rows.append(
                f'<tr><th scope="row">{_e(v.get("title") or v.get("juror"))}{veto}</th>'
                f"<td><span class='pill {_STANCE_CLASS.get(stance, 'none')}'>"
                f"{_e(_STANCE_TEXT.get(stance, stance or None))}</span></td>"
                f"<td class='num'>{_fmt_pct(v.get('confidence'), digits=0)}</td>"
                f'<td class="why">{_e(v.get("rationale"))}{extra}</td></tr>')
        table = ('<div class="table-wrap"><table class="jury-votes"><thead><tr><th scope="col">Jurado</th>'
                 '<th scope="col">Voto</th><th scope="col" class="num">Confianza</th><th scope="col">Motivo</th>'
                 f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')
    else:
        table = '<p class="empty">El jurado no registró votos.</p>'

    ctx = _mapping(jury.get("context"))
    context = (f'<p class="muted small">Contexto usado: {_fmt_int(ctx.get("total_tokens"))} tokens en total '
               f'(máx. {_fmt_int(ctx.get("max_tokens_per_juror"))} por jurado, presupuesto '
               f'{_fmt_int(ctx.get("budget_tokens_per_juror"))}).</p>')
    return f"""
  <section class="jury" aria-labelledby="senal-{idx}-jurado">
    <h4 id="senal-{idx}-jurado">Jurado de decisión <span class="pill {v_cls}">Jurado: {_e(verdict or None)}</span></h4>
    <p>{_e(jury.get("verdict_text"))}</p>
    {"".join(lines)}
    <details class="more">
      <summary>Votos del jurado</summary>
      {table}
    </details>
    {context}
  </section>"""


def _signal_card(sig: Mapping[str, Any], idx: int) -> str:
    action = str(sig.get("action") or "")
    status = str(sig.get("status") or "")
    a_cls = _ACTION_CLASS.get(action, "none")
    s_cls = "ok" if status == "VALIDADA" else "info"
    ind = _mapping(sig.get("indicators"))
    dq = _mapping(sig.get("data_quality"))
    val = _mapping(sig.get("validation"))
    symbol = str(sig.get("symbol") or "")

    explanation = _ACTION_TEXT.get(action, "Acción no reconocida: revisar antes de actuar.")
    if status != "VALIDADA":
        explanation += " Es solo informativa: no se recomienda invertir."

    stale = ""
    if dq.get("stale"):
        age = _fmt_int(dq.get("last_bar_age_bars"))
        stale = (f'<p class="warn" role="note"><strong>⚠ Datos desactualizados.</strong> La última vela tiene '
                 f"{age} velas de antigüedad; la señal puede no reflejar el mercado actual.</p>")

    facts = [
        ("Precio de cierre", _fmt_price(sig.get("close"))),
        ("Stop (2 ATR)", _fmt_price(sig.get("stop_price"))),
        ("Tamaño sugerido", _fmt_pct(sig.get("suggested_fraction")) + " del capital"),
        *([("Exposición objetivo", _fmt_pct(sig.get("target_exposure")))]
          if sig.get("target_exposure") is not None else []),
        ("Estrategia", _e(sig.get("strategy_label") or sig.get("strategy"))),
        ("Vela analizada", _fmt_ts(sig.get("bar_timestamp"))),
        ("Marco temporal", _e(sig.get("timeframe"))),
    ]
    indicators = [
        ("RSI 14", _fmt_num(ind.get("rsi_14"), 1)),
        ("EMA 20", _fmt_price(ind.get("ema_20"))),
        ("EMA 50", _fmt_price(ind.get("ema_50"))),
        ("SMA 200", _fmt_price(ind.get("sma_200"))),
        ("ATR 14", _fmt_price(ind.get("atr_14"))),
        ("MACD / señal", f'{_fmt_num(ind.get("macd"))} / {_fmt_num(ind.get("macd_signal"))}'),
    ]
    dl = "".join(f"<div><dt>{_e(k)}</dt><dd>{v}</dd></div>" for k, v in facts)
    il = "".join(f"<div><dt>{_e(k)}</dt><dd>{v}</dd></div>" for k, v in indicators)

    failures = [f for f in _list(val.get("failures")) if f not in (None, "")]
    fail_html = ""
    if failures:
        items = "".join(f"<li>{_e(f)}</li>" for f in failures)
        fail_html = f'<div class="failures"><h4>Por qué no está validada</h4><ul>{items}</ul></div>'

    quality = (f'<p class="muted small">Datos: {_fmt_int(dq.get("rows"))} velas, de {_fmt_ts(dq.get("first"))} a '
               f'{_fmt_ts(dq.get("last"))}; mayor hueco {_fmt_int(dq.get("largest_gap_bars"))} velas. '
               f'Combinaciones probadas: {_fmt_int(val.get("n_trials"))}; Sharpe deflactado (prob.): '
               f'{_fmt_pct(val.get("deflated_sharpe_oos"))}.</p>')

    jury = sig.get("jury")
    jury_html = _jury_section(jury, idx) if isinstance(jury, Mapping) else ""

    return f"""
<article class="card" id="senal-{idx}" aria-labelledby="senal-{idx}-h">
  <header class="card-head">
    <div>
      <h3 id="senal-{idx}-h">{_e(symbol)} <span class="muted">· {_e(sig.get("asset_class"))}</span></h3>
      <p class="muted small">Generada {_fmt_ts(sig.get("created_at"))}</p>
    </div>
    <div class="badges">
      <span class="action {a_cls}">{_e(action)}</span>
      <span class="status {s_cls}">{_e(status)}</span>
    </div>
  </header>
  <p class="explain"><strong>{_e(sig.get("direction"))}.</strong> {_e(explanation)}</p>
  <p class="muted small">{_e(_STATUS_TEXT.get(status, "Estado desconocido."))}</p>
  {stale}
  <div class="card-body">
    <div class="facts">
      <dl class="kv">{dl}</dl>
      <h4>Indicadores</h4>
      <dl class="kv compact">{il}</dl>
    </div>
    <figure class="chart-box">
      <figcaption>Rentabilidad acumulada (%): estrategia frente a comprar y mantener</figcaption>
      {render_equity_svg(val.get("equity"), symbol, f"eq{idx}")}
    </figure>
  </div>
  <details class="more">
    <summary>Métricas de validación</summary>
    {_metrics_table(val)}
    {quality}
  </details>
  {jury_html}
  {fail_html}
</article>"""


def _portfolio(portfolio: Mapping[str, Any]) -> str:
    balances = _mapping(portfolio.get("balances"))
    if balances:
        rows = "".join(f"<tr><td>{_e(asset)}</td><td class='num'>{_fmt_num(amount, 4)}</td></tr>"
                       for asset, amount in sorted(balances.items(), key=lambda kv: str(kv[0])))
        bal = (f'<div class="table-wrap"><table><thead><tr><th scope="col">Activo</th>'
               f'<th scope="col" class="num">Saldo</th></tr></thead><tbody>{rows}</tbody></table></div>')
    else:
        bal = '<p class="empty">Todavía no hay saldos en la cuenta paper.</p>'

    orders = [o for o in _list(portfolio.get("orders")) if isinstance(o, Mapping)]
    orders.sort(key=lambda o: str(o.get("created_at") or ""), reverse=True)
    if orders:
        rows = "".join(
            f"<tr><td>{_fmt_ts(o.get('created_at'))}</td><td>{_e(o.get('symbol'))}</td><td>{_e(o.get('side'))}</td>"
            f"<td class='num'>{_fmt_num(o.get('quantity'), 4)}</td>"
            f"<td class='num'>{_fmt_price(o.get('fill_price'))}</td>"
            f"<td class='num'>{_fmt_num(o.get('notional'))}</td><td class='num'>{_fmt_num(o.get('fee'))}</td>"
            f"<td>{_e(o.get('status'))}</td></tr>"
            for o in orders[:25]
        )
        ord_html = (
            '<div class="table-wrap"><table><thead><tr><th scope="col">Fecha</th><th scope="col">Símbolo</th>'
            '<th scope="col">Lado</th><th scope="col" class="num">Cantidad</th><th scope="col" class="num">Precio</th>'
            '<th scope="col" class="num">Importe</th><th scope="col" class="num">Comisión</th>'
            f'<th scope="col">Estado</th></tr></thead><tbody>{rows}</tbody></table></div>'
        )
    else:
        ord_html = '<p class="empty">Aún no se ha simulado ninguna orden paper.</p>'

    account = portfolio.get("account_id")
    acc = f'<p class="muted small">Cuenta simulada: {_e(account)}</p>' if account else ""
    return (f'<section aria-labelledby="cartera-h"><h2 id="cartera-h">Cartera paper (simulada)</h2>{acc}'
            f'<div class="two-col"><div><h3>Saldos</h3>{bal}</div><div><h3>Órdenes recientes</h3>{ord_html}</div></div>'
            f"</section>")


def _history(history: Iterable[Any]) -> str:
    rows_in = [h for h in history if isinstance(h, Mapping)][:50]
    if not rows_in:
        body = '<p class="empty">Todavía no hay historial de señales.</p>'
    else:
        rows = "".join(
            f"<tr><td>{_fmt_ts(h.get('created_at'))}</td><td>{_e(h.get('symbol'))}</td><td>{_e(h.get('timeframe'))}</td>"
            f"<td>{_fmt_ts(h.get('bar_timestamp'))}</td>"
            f"<td><span class='pill {_ACTION_CLASS.get(str(h.get('action')), 'none')}'>"
            f"{_e(h.get('action'))}</span></td>"
            f"<td>{_e(h.get('direction'))}</td><td>{_e(h.get('status'))}</td><td>{_e(h.get('strategy'))}</td></tr>"
            for h in rows_in
        )
        body = ('<div class="table-wrap"><table><thead><tr><th scope="col">Generada</th><th scope="col">Símbolo</th>'
                '<th scope="col">Marco</th><th scope="col">Vela</th><th scope="col">Acción</th>'
                '<th scope="col">Dirección</th><th scope="col">Estado</th><th scope="col">Estrategia</th></tr></thead>'
                f"<tbody>{rows}</tbody></table></div>")
    return f'<section aria-labelledby="historial-h"><h2 id="historial-h">Historial de señales</h2>{body}</section>'


_CSS = """
:root{color-scheme:light dark;--bg:#f6f7f9;--surface:#fff;--text:#191919;--muted:#5c6370;--border:#dfe3e8;
--grid:#e7eaee;--strat:#257de0;--bench:#c4581f;--hold-bg:rgba(106,76,226,.07);--hold:#6a4ce2;
--buy-bg:#e3f4e6;--buy:#0b6b1d;--sell-bg:#fde7e7;--sell:#a61b1b;--hold-a-bg:#e3eefb;--hold-a:#1a5aa8;
--none-bg:#eceef1;--none:#3f4650;--warn-bg:#fff4d6;--warn:#7a5200;--ok-bg:#e3f4e6;--ok:#0b6b1d}
@media (prefers-color-scheme:dark){:root{--bg:#111315;--surface:#1b1e22;--text:#efefef;--muted:#a3a9b3;
--border:#2f343a;--grid:#2a2e33;--strat:#4b9bf2;--bench:#ee8a52;--hold-bg:rgba(152,135,239,.10);--hold:#9887ef;
--buy-bg:#123a1b;--buy:#8be09b;--sell-bg:#451616;--sell:#ffaaaa;--hold-a-bg:#14304f;--hold-a:#9cc8ff;
--none-bg:#2a2e33;--none:#d0d4da;--warn-bg:#3b2f0d;--warn:#ffd77a;--ok-bg:#123a1b;--ok:#8be09b}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);line-height:1.5;
font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;font-size:16px}
main,.top,.banner{max-width:1180px;margin:0 auto;padding:0 16px}
.top{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:8px;padding-top:20px}
h1{margin:0;font-size:1.7rem}h2{font-size:1.3rem;margin:32px 0 12px}h3{margin:0 0 8px;font-size:1.1rem}
h4{margin:16px 0 6px;font-size:.95rem}
.banner-wrap{position:sticky;top:0;z-index:2;background:var(--warn-bg);border-bottom:1px solid var(--border)}
.banner{color:var(--warn);font-weight:600;padding:10px 16px}
.muted{color:var(--muted)}.small{font-size:.875rem}
.summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-top:16px}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:12px 16px}
.tile .n{font-size:1.9rem;font-weight:700;display:block}.tile .l{color:var(--muted);font-size:.9rem}
.card{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:18px;margin:16px 0}
.card-head{display:flex;flex-wrap:wrap;justify-content:space-between;gap:12px;align-items:flex-start}
.card-head p{margin:0}
.badges{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.action{font-size:1.25rem;font-weight:800;letter-spacing:.03em;padding:6px 16px;border-radius:8px}
.status,.pill{font-size:.8rem;font-weight:700;padding:3px 10px;border-radius:999px;border:1px solid currentColor;
white-space:nowrap}
.buy{background:var(--buy-bg);color:var(--buy)}.sell{background:var(--sell-bg);color:var(--sell)}
.hold{background:var(--hold-a-bg);color:var(--hold-a)}.none{background:var(--none-bg);color:var(--none)}
.ok{background:var(--ok-bg);color:var(--ok)}.info{background:var(--none-bg);color:var(--none)}
.explain{font-size:1.05rem;margin:12px 0 2px}
.warn{background:var(--warn-bg);color:var(--warn);border-radius:8px;padding:8px 12px}
.card-body{display:grid;grid-template-columns:minmax(240px,1fr) minmax(0,2fr);gap:20px;margin-top:12px}
@media (max-width:820px){.card-body,.two-col{grid-template-columns:1fr!important}}
@media (max-width:520px){.chart .axis,.chart .holdout-label{font-size:17px}}
.kv{display:grid;grid-template-columns:1fr 1fr;gap:8px 16px;margin:0}
.kv div{min-width:0}.kv dt{color:var(--muted);font-size:.8rem}.kv dd{margin:0;font-weight:600;
font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.kv.compact dd{font-weight:500}
figure{margin:0}figcaption{font-size:.875rem;color:var(--muted);margin-bottom:4px}
.legend{display:flex;flex-wrap:wrap;gap:14px;font-size:.85rem;margin-bottom:4px}
.key{display:inline-block;width:18px;height:0;border-top:2px solid;vertical-align:middle;margin-right:6px}
.key.strat{border-color:var(--strat)}.key.bench{border-color:var(--bench);border-top-style:dashed}
.key.holdout{width:12px;height:12px;border:1px dashed var(--hold);background:var(--hold-bg)}
.chart{width:100%;height:auto;display:block}
.chart .grid{stroke:var(--grid);stroke-width:1}.chart .zero{stroke:var(--muted);stroke-width:1}
.chart .axis{fill:var(--muted);font-size:11px}
.chart .line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.chart .strat{stroke:var(--strat)}.chart .bench{stroke:var(--bench);stroke-dasharray:5 4}
.chart .holdout-bg{fill:var(--hold-bg)}.chart .holdout{stroke:var(--hold);stroke-width:1.5;stroke-dasharray:3 3}
.chart .holdout-label{fill:var(--hold);font-size:11px;font-weight:700}
.chart .hit{fill:transparent}.chart .hit:hover{fill:rgba(127,127,127,.12)}
.empty{color:var(--muted);font-style:italic;background:var(--bg);border:1px dashed var(--border);
border-radius:8px;padding:16px;text-align:center}
.chart-empty{padding:48px 16px}
details.more{margin-top:14px}details.more summary{cursor:pointer;font-weight:600}
.table-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{border-collapse:collapse;width:100%;font-size:.9rem;font-variant-numeric:tabular-nums;background:var(--surface)}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--border);white-space:nowrap}
thead th{color:var(--muted);font-weight:600;font-size:.8rem}
.metrics td,.num{text-align:right}
.failures{margin-top:12px;border-left:4px solid var(--sell);padding:2px 12px}
.failures ul{margin:4px 0;padding-left:20px}
.jury{margin-top:14px;border-left:4px solid var(--border);padding:2px 12px}
.jury h4{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.jury p{margin:4px 0}
.warn-pill{background:var(--warn-bg);color:var(--warn)}
.jury-votes td.why{white-space:normal;min-width:220px}
.two-col{display:grid;grid-template-columns:1fr 2fr;gap:20px}
section>.two-col>div{background:var(--surface);border:1px solid var(--border);border-radius:12px;
padding:14px;min-width:0}
nav.jump{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
nav.jump a{color:var(--text);text-decoration:none;border:1px solid var(--border);border-radius:999px;
padding:3px 12px;background:var(--surface);font-size:.875rem}
nav.jump a:hover,nav.jump a:focus{border-color:var(--strat)}
footer{max-width:1180px;margin:32px auto;padding:0 16px;color:var(--muted);font-size:.85rem}
"""


DASHBOARD_CSS = _CSS


def render_signal_card(signal: Mapping[str, Any], idx: int) -> str:
    """HTML ya escapado de una señal con su jurado, para la app de escritorio."""
    return _signal_card(signal, idx)


def render_html(data: dict) -> str:
    """Return the complete dashboard as a self-contained HTML document (no network, no JS)."""
    data = data if isinstance(data, Mapping) else {}
    signals = [s for s in _list(data.get("signals")) if isinstance(s, Mapping)]
    portfolio = _mapping(data.get("portfolio"))
    history = _list(data.get("history"))

    n_valid = sum(1 for s in signals if s.get("status") == "VALIDADA")
    n_buy = sum(1 for s in signals if s.get("action") == "COMPRAR")
    n_sell = sum(1 for s in signals if s.get("action") == "VENDER")
    tiles = [
        (len(signals), "Señales analizadas"),
        (n_valid, "Validadas"),
        (n_buy, "Comprar"),
        (n_sell, "Vender"),
    ]
    juries = [_mapping(s.get("jury")) for s in signals if isinstance(s.get("jury"), Mapping)]
    if juries:
        tiles.append((sum(1 for j in juries if j.get("verdict") == "APRUEBA"), "Aprobadas por el jurado"))
    tiles_html = "".join(f'<div class="tile"><span class="n">{_fmt_int(n)}</span><span class="l">{_e(label)}</span>'
                         f"</div>" for n, label in tiles)

    if signals:
        jump = "".join(f'<a href="#senal-{i}">{_e(s.get("symbol"))} · {_e(s.get("action"))}</a>'
                       for i, s in enumerate(signals))
        cards = f'<nav class="jump" aria-label="Ir a la señal">{jump}</nav>' + "".join(
            _signal_card(s, i) for i, s in enumerate(signals))
    else:
        cards = '<p class="empty">No hay señales todavía. Pide a Claude que ejecute el análisis de señales.</p>'

    mode = str(data.get("mode") or "paper")
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
<title>FinancIA2 · Panel de señales</title>
<style>{_CSS}</style>
</head>
<body>
<div class="banner-wrap" role="note"><p class="banner">{_e(PAPER_BANNER)}</p></div>
<header class="top">
  <h1>FinancIA2 <span class="muted small">Panel de señales · modo {_e(mode)}</span></h1>
  <p class="muted small">Generado: {_fmt_ts(data.get("generated_at_utc"))} (UTC)</p>
</header>
<main>
  <section aria-labelledby="resumen-h">
    <h2 id="resumen-h">Resumen</h2>
    <div class="summary">{tiles_html}</div>
  </section>
  <section aria-labelledby="senales-h">
    <h2 id="senales-h">Señales</h2>
    {cards}
  </section>
  {_portfolio(portfolio)}
  {_history(history)}
</main>
<footer>
  <p>Las señales son el resultado de reglas deterministas evaluadas con datos históricos. Un backtest positivo
  no demuestra rentabilidad futura. Ninguna orden real se envía desde este panel.</p>
</footer>
</body>
</html>
"""

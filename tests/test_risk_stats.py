import json
import math
from statistics import NormalDist

import numpy as np
import pytest

from financia2.quant import risk_stats as rs
from financia2.risk.engine import RiskLimits

N01 = NormalDist()


def normal_var_es(level: float, sigma: float = 1.0) -> tuple[float, float]:
    z = N01.inv_cdf(level)
    return sigma * z, sigma * N01.pdf(z) / (1 - level)


def test_bootstrap_indices_shape_range_and_blocks():
    rng = np.random.default_rng(0)
    n, block = 500, 20.0
    idx = rs.stationary_bootstrap_indices(n, block, 200, rng)
    assert idx.shape == (200, n)
    assert idx.min() >= 0 and idx.max() < n
    # Inside a block the index advances by exactly one (circularly); a new block starts with p = 1/block.
    continues = (np.diff(idx, axis=1) % n) == 1
    assert abs(1 - continues.mean() - 1 / block) < 0.01
    # mean_block = 1 => every step is an independent uniform draw (i.i.d. bootstrap)
    iid = rs.stationary_bootstrap_indices(n, 1.0, 50, np.random.default_rng(1))
    assert ((np.diff(iid, axis=1) % n) == 1).mean() < 0.01
    with pytest.raises(ValueError):
        rs.stationary_bootstrap_indices(n, 0.5, 1, rng)


def test_block_length_reacts_to_dependence():
    rng = np.random.default_rng(3)
    iid = rng.normal(size=2000)
    ar = np.empty(2000)
    ar[0] = 0
    for t in range(1, 2000):
        ar[t] = 0.7 * ar[t - 1] + rng.normal()
    assert rs._pw_block_length(iid) < 3
    assert rs._pw_block_length(ar) > 5


def test_student_t_quantiles_match_tables():
    assert rs.student_t_ppf(0.99, 5) == pytest.approx(3.36493, abs=1e-4)
    assert rs.student_t_ppf(0.95, 4) == pytest.approx(2.13185, abs=1e-4)
    assert rs.student_t_ppf(0.975, 1) == pytest.approx(12.7062, abs=1e-3)
    assert rs.student_t_ppf(0.01, 10) == pytest.approx(-2.76377, abs=1e-4)
    # Large nu converges to the Normal; ES of the Normal is pdf(z)/(1-a)
    assert rs.student_t_es(0.99, 1e6) == pytest.approx(normal_var_es(0.99)[1], rel=1e-3)


@pytest.mark.parametrize("level", [0.95, 0.99])
def test_historical_var_cvar_normal(level):
    x = np.random.default_rng(5).normal(0, 0.02, 200_000)
    var, cvar = rs.historical_var_cvar(x, level)
    exp_var, exp_es = normal_var_es(level, 0.02)
    assert var == pytest.approx(exp_var, rel=0.02)
    assert cvar == pytest.approx(exp_es, rel=0.02)
    assert cvar >= var


@pytest.mark.parametrize("level", [0.95, 0.99])
def test_historical_var_cvar_student_t(level):
    nu, scale = 5.0, 0.01
    x = scale * np.random.default_rng(6).standard_t(nu, 400_000)
    var, cvar = rs.historical_var_cvar(x, level)
    assert var == pytest.approx(scale * rs.student_t_ppf(level, nu), rel=0.03)
    assert cvar == pytest.approx(scale * rs.student_t_es(level, nu), rel=0.03)
    assert cvar >= var


def test_bootstrap_metrics_intervals_cover_truth_and_are_deterministic():
    rng = np.random.default_rng(11)
    r = rng.normal(0.0005, 0.01, 1500)
    a = rs.bootstrap_metrics(r, 252, n_boot=400, seed=7)
    b = rs.bootstrap_metrics(r, 252, n_boot=400, seed=7)
    assert a == b
    tail = a["tail_risk"]
    exp_var, exp_es = normal_var_es(0.99, 0.01)
    assert tail["var_99_1d"]["p05"] <= exp_var * 1.05 and tail["var_99_1d"]["p95"] >= exp_var * 0.95
    assert tail["cvar_99_1d"]["p05"] <= exp_es * 1.05 and tail["cvar_99_1d"]["p95"] >= exp_es * 0.95
    for lvl in (95, 99):
        for h in ("1d", "10d"):
            assert tail[f"cvar_{lvl}_{h}"]["point"] >= tail[f"var_{lvl}_{h}"]["point"]
    # 10-day VaR from overlapping block sums, roughly sqrt(10) x for i.i.d. data (not imposed)
    ratio = tail["var_99_10d"]["point"] / tail["var_99_1d"]["point"]
    assert 2.0 < ratio < 4.0
    m = a["metrics"]
    assert m["sharpe"]["p05"] < m["sharpe"]["p50"] < m["sharpe"]["p95"]
    assert 0.0 <= m["prob_sharpe_positive"] <= 1.0
    assert m["max_drawdown"]["p05"] > 0


def test_mcmc_recovers_student_t_parameters():
    rng = np.random.default_rng(42)
    mu, sigma, nu = 0.05, 0.8, 5.0
    z = mu + sigma * rng.standard_t(nu, 3000)
    fit = rs.mcmc_student_t(z, n_samples=1500, seed=1)
    assert abs(np.median(fit.mu) - mu) < 0.05
    assert abs(np.median(fit.sigma) - sigma) < 0.05
    assert abs(np.median(fit.nu) - nu) < 1.5
    assert all(v < 1.05 for v in fit.rhat.values())
    assert min(fit.ess.values()) > 200
    assert all(0.1 < a < 0.5 for a in fit.acceptance_rate)
    again = rs.mcmc_student_t(z, n_samples=1500, seed=1)
    assert np.array_equal(fit.draws["mu"], again.draws["mu"])


def test_posterior_predictive_scales_with_current_vol():
    z = np.random.default_rng(8).standard_t(6, 1000)
    fit = rs.mcmc_student_t(z, n_samples=500, seed=2)
    low = rs.posterior_predictive_risk(fit, 0.01, seed=3)
    high = rs.posterior_predictive_risk(fit, 0.02, seed=3)
    assert high["cvar_99_1d"]["p50"] == pytest.approx(2 * low["cvar_99_1d"]["p50"], rel=1e-4)
    c = low["cvar_99_1d"]
    assert c["p05"] <= c["p50"] <= c["p95"]
    assert low["cvar_99_1d"]["p50"] >= low["var_99_1d"]["p50"] >= low["var_95_1d"]["p50"]


def test_risk_profile_json_safe_and_sizing_source():
    rng = np.random.default_rng(9)
    r = 0.01 * rng.standard_t(5, 800) / math.sqrt(5 / 3)
    profile = rs.risk_profile(r, bars_per_year=365, method="both", n_boot=300, n_samples=800)
    json.dumps(profile, allow_nan=False)
    assert profile["cvar_source"] in {"mcmc_posterior_p95", "bootstrap_point"}
    assert profile["cvar_99_1d_for_sizing"] > 0
    short = rs.risk_profile(r[:20])
    json.dumps(short, allow_nan=False)
    assert short["cvar_99_1d_for_sizing"] is None and short["warnings"]
    flat = rs.risk_profile(np.zeros(500))
    assert flat["cvar_99_1d_for_sizing"] is None
    with pytest.raises(ValueError):
        rs.risk_profile(r, method="garch")


def test_risk_limits_from_settings_reads_cvar_limit():
    limits = RiskLimits.from_settings({"max_position_cvar_fraction": 0.015, "allow_short": False, "max_leverage": 1})
    assert limits.max_position_cvar_fraction == 0.015
    assert RiskLimits.from_settings(None) == RiskLimits()
    with pytest.raises(ValueError):
        RiskLimits.from_settings({"max_position_cvar_fraction": float("nan")})

"""Unit tests for pure dashboard formatting and table-preparation helpers."""
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

from warehouse_dashboard.formatting import (
    component_label,
    format_dataset_caption,
    format_delta_pct,
    money,
    money_unit,
    pct,
    policy_label,
    prepare_comparison_table,
    prepare_diagnostics_table,
    prepare_inventory_table,
    prepare_jobs_table,
    prepare_network_sku_table,
    seconds_fmt,
    units,
)

ROOT = Path(__file__).resolve().parents[1]


def test_scalar_formatters_trim_unneeded_decimals():
    assert money(2845440.528000001) == "$2,845,441"
    assert money(None) == "—"
    assert money(float("nan")) == "—"
    assert money_unit(1.6688869) == "$1.67"
    assert units(57831.0) == "57,831"
    assert units(127.263036) == "127.3"
    assert units(None) == "—"
    assert pct(0.95484055) == "95.5%"
    assert pct(1.2817e-16, decimals=2) == "0.00%"
    assert pct(float("nan")) == "—"
    assert seconds_fmt(0.056329) == "0.06 s"
    assert seconds_fmt(216.76268) == "216.8 s"
    assert format_delta_pct(95.8, 100.0) == "-4.2%"
    assert format_delta_pct(100.0001, 100.0) == "0.0%"
    assert policy_label("S04_myopic_network") == "S04 Myopic network"
    assert policy_label("rolling_4") == "Rolling H=4"
    assert component_label("shortage_cost") == "Shortage penalty"


def test_prepare_comparison_table_rounds_and_computes_per_capacity_deltas():
    df = pd.read_csv(ROOT / "results/strategy_study/sensitivity.csv")
    table = prepare_comparison_table(df)
    assert "method" not in table.columns
    assert "policy" in table.columns and "vs_greedy" in table.columns
    # Exact whole dollars and 1-decimal percentages
    assert np.allclose(table["objective"], np.rint(table["objective"]))
    assert np.allclose(table["direct_cost"], np.rint(table["direct_cost"]))
    assert (table["fill_rate_pct"] <= 100.0).all() and (table["fill_rate_pct"] >= 0.0).all()
    # One "Baseline" per capacity level (80, 100, 120)
    baselines = table[table["vs_greedy"] == "Baseline"]
    assert list(baselines["capacity_pct"]) == [80, 100, 120]
    assert (baselines["policy"] == "S02 Greedy").all()
    # Cost per unit rounded to cents
    assert (table["cost_per_fulfilled"] == table["cost_per_fulfilled"].round(2)).all()


def test_prepare_comparison_table_handles_minimal_guest_row():
    row = pd.DataFrame([
        {"method": "S02_greedy", "objective": 100.4, "direct_cost": 80.1, "shortage_cost": 20.3, "fill_rate": 0.9, "unmet": 10.0}
    ])
    table = prepare_comparison_table(row)
    assert table.loc[0, "policy"] == "S02 Greedy"
    assert table.loc[0, "objective"] == 100
    assert table.loc[0, "fill_rate_pct"] == 90.0
    assert table.loc[0, "vs_greedy"] == "Baseline"


def test_prepare_diagnostics_table_cleans_duplicates_and_tiny_gaps():
    df = pd.read_csv(ROOT / "results/strategy_study/solver_diagnostics.csv")
    table = prepare_diagnostics_table(df)
    assert "method" not in table.columns
    assert "policy" in table.columns
    assert "gap_pct" in table.columns
    non_null_gaps = table["gap_pct"].dropna()
    # Machine-epsilon dispatch gaps snapped cleanly to 0.0
    assert (non_null_gaps >= 0.0).all()
    assert (table["seconds"] == table["seconds"].round(2)).all()
    assert set(table["termination"]).issubset({"Optimal", "Time limit", "Heuristic"})


def test_prepare_network_inventory_and_jobs_tables():
    inv = pd.DataFrame([
        {"week": 1, "sku": "SKU001", "dc": "DC01", "area": "auto", "opening": 0.0, "arrivals": 0.0, "placed": 0.0, "picked": 0.0, "ending": 0.0, "level": "DC", "balance_error": 1e-15},
        {"week": 1, "sku": "SKU002", "dc": "DC01", "area": "auto", "opening": 10.0, "arrivals": 0.0, "placed": 48.0, "picked": 45.263, "ending": 12.737, "level": "DC", "balance_error": 0.0},
    ])
    net = prepare_network_sku_table(inv)
    assert net.iloc[0]["sku"] == "SKU002"
    assert net.iloc[0]["picked"] == pytest.approx(45.3)
    assert net.iloc[0]["ending"] == pytest.approx(12.7)

    led = prepare_inventory_table(inv)
    assert "level" not in led.columns and "balance_error" not in led.columns
    assert list(led.columns) == ["week", "sku", "dc", "area", "opening", "arrivals", "placed", "picked", "ending"]

    jobs = prepare_jobs_table([
        {"id": "12345678-abcd-ef00-1234-567890abcdef", "name": "Demo", "status": "completed", "created_at": "2026-12-31T11:15:02.123456Z", "runtime_seconds": 14.3829},
        {"id": "abcdef12-0000-0000-0000-000000000000", "name": "Queued", "status": "queued", "created_at": None, "runtime_seconds": None},
    ])
    assert list(jobs["job_id"]) == ["12345678", "abcdef12"]
    assert list(jobs["created"]) == ["2026-12-31 11:15", "—"]
    assert jobs.loc[0, "runtime_seconds"] == pytest.approx(14.4)
    assert pd.isna(jobs.loc[1, "runtime_seconds"])


def test_format_dataset_caption():
    cap = format_dataset_caption(
        {"n_skus": 1000, "n_dcs": 3, "n_regions": 5, "weeks": 12, "time_limit": 30.0, "mip_gap": 0.05, "relax_future": True},
        "reference",
    )
    assert "1,000 SKUs" in cap
    assert "30s limit" in cap
    assert "5% gap" in cap
    assert "LP lookahead (t≥1)" in cap
    assert "Reference benchmark" in cap

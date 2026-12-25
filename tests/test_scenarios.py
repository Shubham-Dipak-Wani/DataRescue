"""Every scenario: the fault is detected by an error contract (or only a warning for false alarms), the hidden truth passes,
and the hidden reference repair reproduces the truth exactly. This is what makes the benchmark's ground truth trustworthy."""
import os
import pytest
from datarescue.warehouse.faults import suite, build
from datarescue.warehouse.pipeline import run_pipeline
from datarescue.warehouse.contracts import run_contracts, summarize
from grading import compare_to_truth, all_match
from reference_repairs import reference, TEMPTING_WRONG


@pytest.mark.parametrize("sc", suite(), ids=lambda s: s.id)
def test_scenario_is_detectable_and_repairable(sc, tmp_path):
    ws, truth = build(sc, str(tmp_path / sc.id))
    broken = summarize(run_contracts(ws))
    assert not summarize(run_contracts(truth))["errors"]
    if sc.family == "false_alarm":
        assert not broken["errors"] and broken["warnings"] == ["revenue_anomaly"]
        return
    assert broken["errors"]
    run_pipeline(ws, overrides=reference(sc))
    assert all_match(compare_to_truth(ws.db_path, truth.db_path, ws.step_names()))
    assert not summarize(run_contracts(ws))["errors"]


def test_blanket_unit_fix_is_rejected_by_history_preservation(tmp_path):
    sc = next(s for s in suite() if s.id == "unit_cents_01")
    ws, truth = build(sc, str(tmp_path / "w"))
    run_pipeline(ws, overrides=TEMPTING_WRONG["unit_cents_01"])
    errs = summarize(run_contracts(ws))["errors"]
    assert "history_preserved" in errs and not all_match(compare_to_truth(ws.db_path, truth.db_path, ws.step_names()))


def test_agent_connection_cannot_read_files_or_write(tmp_path):
    import duckdb
    sc = next(s for s in suite() if s.id == "enum_01")
    ws, _ = build(sc, str(tmp_path / "w"))
    con = ws.connect_ro()
    with pytest.raises(duckdb.Error):
        con.execute("SELECT * FROM read_csv('/etc/hostname')").fetchall()
    with pytest.raises(duckdb.Error):
        con.execute("DELETE FROM raw_payments")


def test_truth_is_outside_agent_workspace(tmp_path):
    sc = suite()[0]
    ws, truth = build(sc, str(tmp_path / "w"))
    assert not os.path.commonpath([ws.root, truth.root]) == ws.root
    assert not os.path.exists(os.path.join(ws.root, "truth"))


def test_live_run_overreach_on_refunds_is_rejected(tmp_path):
    """From the second live run: the Repairer also divided v2 *refunds* by 100 (the docs say 'v2 records', but refund exports
    stayed in major units). Payments were right, refunds 100x too small, and no contract caught it. refund_matches_policy does."""
    sc = next(s for s in suite() if s.id == "unit_cents_01")
    ws, truth = build(sc, str(tmp_path / "w"))
    pay = ("SELECT p.payment_id, p.order_id, CAST(p.captured_at AS DATE) AS pay_date, p.currency, CAST(ROUND(CASE WHEN p.api_version = 'v2' "
           "THEN p.amount * 0.01 * r.rate_to_usd ELSE p.amount * r.rate_to_usd END, 2) AS DECIMAL(18,2)) AS amount_usd "
           "FROM raw_payments AS p JOIN fx_rates AS r ON p.currency = r.currency WHERE p.status = 'captured'")
    ref = ("SELECT f.refund_id, f.payment_id, CAST(f.refunded_at AS DATE) AS refund_date, CAST(ROUND(CASE WHEN f.api_version = 'v2' "
           "THEN f.amount * 0.01 * r.rate_to_usd ELSE f.amount * r.rate_to_usd END, 2) AS DECIMAL(18,2)) AS amount_usd "
           "FROM raw_refunds AS f JOIN raw_payments AS p ON f.payment_id = p.payment_id JOIN fx_rates AS r ON p.currency = r.currency")
    run_pipeline(ws, overrides={"stg_payments": pay, "stg_refunds": ref})
    assert "refund_matches_policy" in summarize(run_contracts(ws))["errors"]
    assert not all_match(compare_to_truth(ws.db_path, truth.db_path, ws.step_names()))
    run_pipeline(ws, overrides={"stg_payments": pay})                      # payments-only fix: matches the truth
    assert not summarize(run_contracts(ws))["errors"]


def test_live_run_currency_fix_that_keeps_lowercase_codes_is_rejected(tmp_path):
    """From the full live run: the fix joined on UPPER(currency) (amounts right) but kept 'gbp' in stg_payments.currency.
    It passed every contract and was applied, but did not match the truth. currency_code_canonical now rejects it."""
    sc = next(s for s in suite() if s.id == "currency_02")
    ws, truth = build(sc, str(tmp_path / "w"))
    body = ("SELECT p.payment_id, p.order_id, CAST(p.captured_at AS DATE) AS pay_date, {cur} AS currency, "
            "ROUND(p.amount * r.rate_to_usd, 2) AS amount_usd FROM raw_payments AS p JOIN fx_rates AS r "
            "ON UPPER(p.currency) = r.currency WHERE p.status = 'captured'")
    run_pipeline(ws, overrides={"stg_payments": body.format(cur="p.currency")})
    assert "currency_code_canonical" in summarize(run_contracts(ws))["errors"]
    run_pipeline(ws, overrides={"stg_payments": body.format(cur="UPPER(p.currency)")})
    assert not summarize(run_contracts(ws))["errors"]
    assert all_match(compare_to_truth(ws.db_path, truth.db_path, ws.step_names()))

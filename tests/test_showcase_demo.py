"""Tests for the isolated full-load synthetic showcase seeding script."""

from fastapi.testclient import TestClient

from scripts.showcase_demo import create_showcase_app


def test_showcase_seeds_regimes_forecasting_incidents_cbr_and_lab_backtest(tmp_path):
    app = create_showcase_app(tmp_path / "showcase", serve_frontend=False)
    with TestClient(app) as client:
        summary = app.state.showcase_summary
        assert summary["origin"] == "synthetic"
        assert len(summary["regimes"]) == 2

        # 1. Production state has active regime and pending incident.
        state = client.get("/api/state").json()
        assert state["context"]["active_regime"]["recipe_code"] == "PCB-A102-STD"
        regimes = client.get("/api/regimes").json()
        assert regimes["total"] == 2

        # 2. Streaming forecasting & distribution shift are warmed up (not stuck in warmup).
        fc = client.get("/api/forecasting").json()
        sharp = fc["series"]["sharpness"]["envelope"]
        assert sharp["status"] == "ok"
        assert sharp["quantiles"] and sharp["quantiles"][0]["p10"] is not None
        assert sharp["quantiles"][0]["p90"] is not None
        assert fc["distribution_shift"]["status"] == "ok"
        assert fc["distribution_shift"]["metrics"]["sharpness"]["psi"] is not None

        # 3. Pending incident has heatmap PNG + spatial_evidence, and RCA tools respond cleanly.
        session = state["session"]
        pending_id = summary["incident_pending_id"]
        bundle = client.get(f"/api/sessions/{session}/incidents/{pending_id}").json()
        assert bundle["event"]["payload"]["images"].get("heatmap")
        assert bundle["event"]["payload"]["snapshot"].get("spatial_evidence")
        rca = client.get(f"/api/sessions/{session}/incidents/{pending_id}/rca-tools").json()
        assert rca["read_only"] is True and rca["tool_results"]

        # 4. CBR fault memory & shift briefing & compliance audit package all work.
        cases = client.get("/api/fault-cases").json()["items"]
        assert any(item["case_id"] == summary["fault_case_id"] for item in cases)
        briefing = client.get("/api/shift-briefing", params={"session": session}).json()
        assert (
            briefing["briefing_sha256"]
            and briefing["totals"]["incidents"] >= 3
            and briefing["provenance_summary"]["contains_synthetic"] is True
        )
        audit = client.get(f"/api/sessions/{session}/audit-package")
        assert audit.status_code == 200 and audit.headers["content-type"] == "application/zip"

        # 5. Lab has completed replay evaluation AND completed rolling-origin forecast backtest.
        lab_eval = client.get(
            f"/api/lab/sessions/{summary['lab_replay_session']}/evaluation"
        )
        assert lab_eval.status_code == 200
        report = client.get(
            f"/api/lab/forecasting/reports/{summary['lab_backtest_report_id']}"
        ).json()
        assert len(report["candidates"]) == 3
        assert report["protocol"]["clock_policy"]["mode"] == "synthetic_clock"

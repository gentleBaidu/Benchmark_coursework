"""离线回归测试。真实连接如果意外触发，直接让测试失败。"""
import csv
import io
import json

import pytest
from fastapi.testclient import TestClient

from backend import api, demo, registry, runner
from backend.model_client import OpenAICompatClient
from backend.store import LocalRunStore


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = LocalRunStore(str(tmp_path))
    monkeypatch.setattr(api, "store", store)
    monkeypatch.setattr(api, "manager", runner.RunManager(store))
    monkeypatch.delenv("BENCHMARK_MIN_VALID_RATE", raising=False)
    monkeypatch.setattr("backend.model_client.urllib.request.urlopen", lambda *a, **kw: pytest.fail("外部请求"))
    configs = [registry.DEFAULT_MODEL] + [
        dict(registry.get_model(mid), enabled=True, base_url="http://fixture.invalid/v1", model_name=mid)
        for mid in registry.BASELINE_IDS]
    monkeypatch.setattr(registry, "_load", lambda: configs)
    monkeypatch.setattr(runner, "load_from_db", lambda **kw: demo.questions("history"))
    with TestClient(api.app) as http:
        yield http


def wait():
    worker = api.manager._worker
    if worker:
        worker.join(5)
        assert not worker.is_alive()


def submit(client, **overrides):
    response = client.post("/api/runs", json={"subject": "history", "model_id": "qwen3.5-9b",
                                             "benchmark": True, "full_dataset": True, **overrides})
    assert response.status_code == 202, response.text
    wait()
    return response.json()["run_id"]


def test_accuracy_export_and_threshold(client, monkeypatch):
    replies = iter(["C", "A", "B", "A", "A or B"])
    monkeypatch.setattr(OpenAICompatClient, "complete", lambda *a, **kw: {"text": next(replies)})
    rid = submit(client)
    path = f"/api/runs/{rid}"
    report = client.get(path + "/report").json()
    for row in (client.get(path).json(), client.get("/api/runs").json()["items"][0], report["overall"]):
        assert row["accuracy"] == row["accuracy_over_total"] == 0.6
        assert row["valid_accuracy"] == 0.75 and row["valid_over_total"] == 0.8
    assert report["comparison"]["score"] == 0.6
    assert report["by_option_count"][0]["total"] == 5
    assert report["comparison"]["warnings"] == ["invalid_answers"]
    rows = list(csv.DictReader(io.StringIO(client.get(path + "/export?filter=wrong").text.lstrip("\ufeff"))))
    assert [r["question_id"] for r in rows] == ["demo-history-4"]
    assert client.get(path + "/export?filter=invalid&fmt=jsonl").json()["question_id"] == "demo-history-5"
    audit = client.get(path + "/audit")
    assert audit.json()["overall"]["correct"] == 3
    assert all(term not in audit.text for term in ("fixture.invalid", "raw_output", "题目", "_questions"))
    monkeypatch.setenv("BENCHMARK_MIN_VALID_RATE", "0.81")
    assert client.get(path + "/report").json()["comparison"]["reason"] == "low_valid_rate"
    monkeypatch.setenv("BENCHMARK_MIN_VALID_RATE", "0.8")
    assert client.get(path + "/report").json()["comparison"]["eligible"]


def test_all_invalid_cannot_count(client, monkeypatch):
    monkeypatch.setattr(OpenAICompatClient, "complete", lambda *a, **kw: {"text": "A or B"})
    ids = [submit(client, model_id=mid) for mid in registry.BASELINE_IDS]
    params = [("run_id", rid) for rid in ids]
    for rid in ids:
        report = client.get(f"/api/runs/{rid}/report").json()
        assert report["comparison"]["reason"] == "no_valid_answers"
        assert report["comparison"]["score"] is None
    assert client.get("/api/comparisons", params=params).status_code == 409
    assert not client.get("/api/baseline/progress", params=params).json()["scope_ready"]
    assert client.post("/api/course/report", json={"stage": "baseline", "run_ids": ids}).status_code == 409


def test_demo_isolated(client, monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail("模拟模式不应读取数据库或模型服务配置")
    api.manager.demo_mode = True
    monkeypatch.setattr(api, "subject_stats", forbidden)
    monkeypatch.setattr(runner, "load_from_db", forbidden)
    monkeypatch.setattr(registry, "_load", forbidden)
    assert client.get("/api/health").json()["database"]["status"] == "skipped"
    assert client.get("/api/models").json()["models"][0]["service_status"] == "mock"
    assert client.get("/api/dataset/coverage").json()["reason"] == "demo_mode"
    assert len(client.get("/api/subjects").json()["subjects"]) == 2
    assert client.post("/api/models/qwen3.5-9b/probe").status_code == 409
    assert client.post("/api/runs", json={"model_id": "qwen3.5-9b", "subject": "history"}).status_code == 400
    assert client.post("/api/runs", json={"model_id": "mock", "subject": "history", "benchmark": True}).status_code == 400
    rid = submit(client, model_id="mock", benchmark=False)
    report = client.get(f"/api/runs/{rid}/report").json()
    assert report["dataset"]["source"] == "demo" and not report["comparison"]["eligible"]
    assert report["overall"]["done"] == 5
    res = client.post("/api/runs/batch", json={"model_ids": ["mock"], "subject": "math"})
    assert res.status_code == 202
    wait()


def test_batch_preflight(client, monkeypatch):
    seen = []
    monkeypatch.setattr(OpenAICompatClient, "complete", lambda *a, **kw: seen.append(1) or {"text": "A"})
    body = {"model_ids": ["missing", *registry.BASELINE_IDS], "subject": "history", "full_dataset": True}
    before = client.post("/api/runs/preflight", json=body).json()
    assert before["models"] == list(registry.BASELINE_IDS) and not before["ready"]
    assert before["errors"][0]["status_code"] == 404
    assert not seen and api.store.list_runs()[0] == 0
    api.manager.max_queue = 1
    assert client.post("/api/runs/batch", json=body).status_code == 409
    assert api.store.list_runs()[0] == 0
    api.manager.max_queue = 2
    result = client.post("/api/runs/batch", json=body).json()
    wait()
    assert len(result["runs"]) == 2 and len(seen) == 10 and len(result["errors"]) == 1
    assert {api.store.get_summary(r["run_id"])["paper_id"] for r in result["runs"]} == {before["paper_id"]}
    registry.get_model(registry.BASELINE_IDS[1])["max_tokens"] = 100
    check = client.post("/api/runs/preflight", json=body).json()
    assert len(check["errors"]) == 2 and len(seen) == 10


def test_service_status(client, monkeypatch):
    def state():
        return client.get("/api/models").json()["models"][1]["service_status"]
    assert state() == "configured"
    for answer, expected in [("A", "verified"), ("", "error")]:
        monkeypatch.setattr(OpenAICompatClient, "complete", lambda *a, **kw: {"text": answer, "http_status": 200})
        assert client.post("/api/models/qwen3.5-9b/probe").status_code == 200
        assert state() == expected
    new_config = {"id": "qwen3.5-9b", "provider": "vllm", "enabled": False, "name": "test"}
    monkeypatch.setattr(registry, "_load", lambda: [registry.DEFAULT_MODEL, new_config])
    assert state() == "disabled"


def test_crash_recovery_and_snapshot(client, tmp_path, monkeypatch):
    run, job = api.manager.prepare("mock", "history", 3)
    rid = run["run_id"]
    api.store.create_run(run)
    paper = tmp_path / f"{rid}.paper"
    original_time = paper.stat().st_mtime_ns
    assert "_questions" not in api.store.get_summary(rid)
    first = job["questions"][0]
    api.store.add_item(rid, {"question_id": first.id, "is_correct": True, "pred": first.answer,
                             "error_type": "", "latency_ms": 3})
    api.store.update_run(rid, done=0, correct=0)
    assert api.store.fail_stale() == 1
    assert client.get(f"/api/runs/{rid}").json()["done"] == 1
    monkeypatch.setattr(runner, "load_from_db", lambda **kw: pytest.fail("补测不应重新取题"))
    response = client.post(f"/api/runs/{rid}/resume")
    assert response.status_code == 202, response.text
    wait()
    result = response.json()
    assert result["remaining"] == 2 and result["reused"] == 1
    new_id = result["run_id"]
    assert len(api.store.get_items(new_id)) == 3
    assert client.post(f"/api/runs/{new_id}/resume").status_code == 409
    assert paper.stat().st_mtime_ns == original_time
    assert api.store.get_run(new_id)["paper_id"] == run["paper_id"]
    assert client.delete(f"/api/runs/{rid}").status_code == 200
    assert not paper.exists() and api.store.get_paper_run(new_id)["_questions"]


@pytest.mark.parametrize("enable", [False, True])
def test_startup_resume_is_opt_in(tmp_path, monkeypatch, enable):
    monkeypatch.setenv("BENCHMARK_AUTO_RESUME", "1" if enable else "0")
    store = LocalRunStore(str(tmp_path))
    manager = runner.RunManager(store, demo_mode=True)
    monkeypatch.setattr(api, "store", store)
    monkeypatch.setattr(api, "manager", manager)
    first, _ = manager.prepare("mock", "history", 2)
    second, _ = manager.prepare("mock", "history", 2)
    store.create_run(first)
    store.create_run(second)
    store.update_run(second["run_id"], status="cancelling")
    with TestClient(api.app) as http:
        wait()
        rows = http.get("/api/runs").json()["items"]
        assert len(rows) == 2 + int(enable)
        if enable:
            resumed, = [row for row in rows if row["retry_failed"]]
            assert resumed["replay_run_id"] == first["run_id"]
            assert resumed["status"] == "succeeded" and resumed["done"] == 2
        assert store.get_summary(second["run_id"])["status"] == "failed"


def test_postgres_stale_ids(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from backend.db_store import DbRunStore
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [
        {"id": "running", "cancelling": None}, {"id": "stopping", "cancelling": "true"}]
    store = DbRunStore()
    monkeypatch.setattr(store, "_transaction", lambda **kw: nullcontext(conn))
    ids = []
    assert store.fail_stale(interrupted=ids) == 2
    assert ids == ["running"]


def test_weighted_speed_and_ties():
    from backend.course_report import _aggregate
    def subject(total, correct, latency):
        return {"results": [dict(model_id=mid, model_name=mid, model_version="v", parameters_b=9,
                                 task1_group="qwen3.5", total=total, correct=correct, scored=total, invalid=0,
                                 truncated=0, latency_count=total, latency_sum_ms=latency, tokens_in=4,
                                 tokens_out=3, retry_failed=False) for mid in ("a", "b")]}
    results = _aggregate([subject(1, 0, 100), subject(3, 2, 60)])
    assert [row["rank"] for row in results] == [1, 1]
    assert results[0]["avg_latency_ms"] == 40 and results[0]["score"] == 0.5

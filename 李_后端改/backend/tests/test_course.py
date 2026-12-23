"""仅使用固定题目和内存应答，验证接口、题目覆盖与成绩口径。"""
import csv
import io
import json
from contextlib import nullcontext
from math import comb

import pytest
from fastapi.testclient import TestClient

from backend import api, coverage, db_repo, registry, runner, stats
from backend.model_client import OpenAICompatClient
from backend.models import Question
from backend.store import LocalRunStore


@pytest.fixture
def course(tmp_path, monkeypatch):
    store = LocalRunStore(str(tmp_path / "store"))
    monkeypatch.setattr(api, "store", store)
    monkeypatch.setattr(api, "manager", runner.RunManager(store))
    monkeypatch.setenv("BENCHMARK_DATASET_VERSION", "class-1")
    manifest = tmp_path / "class.json"
    manifest.write_text(json.dumps({"version": "class-1", "subjects": {
        "math": {"group1": ["m1"]}, "history": {"group2": ["h1", "h2"], "group3": ["h3"]}}}))
    monkeypatch.setenv("BENCHMARK_CLASS_MANIFEST", str(manifest))
    data = [Question(qid, code, qid, {"A": "甲", "B": "乙"}, "A", subject_code=code)
            for qid, code in (("m1", "math"), ("h1", "history"), ("h2", "history"), ("h3", "history"))]
    monkeypatch.setattr(db_repo, "load_from_db", lambda: data)
    monkeypatch.setattr(runner, "load_from_db", lambda subject, **kw: [q for q in data if q.subject_code == subject])
    configs = [dict(m, enabled=True, model_name=m["id"], base_url="http://fixture.invalid/v1",
                    deployment={"kind": "local"}) for m in registry.validate() if m.get("task")]
    registry._validate(configs, "fixture")
    monkeypatch.setattr(registry, "_load", lambda: configs)

    def answer(self, prompt, **kwargs):
        if "h3" in prompt:
            return {"text": "A or B"}
        if "h1" in prompt or ("m1" in prompt and self.model == "qwen2.5-7b"):
            return {"text": "B"}
        return {"text": "A"}

    monkeypatch.setattr(OpenAICompatClient, "complete", answer)
    with TestClient(api.app) as client:
        yield client


def batch(client, subject, models=registry.BASELINE_IDS, **opts):
    response = client.post("/api/runs/batch", json={"subject": subject, "model_ids": list(models),
                                                    **(opts or {"full_dataset": True})})
    assert response.status_code == 202 and not response.json()["errors"], response.text
    if (worker := api.manager._worker):
        worker.join(timeout=5)
        assert not worker.is_alive()
    return [run["run_id"] for run in response.json()["runs"]]


def test_baseline_and_class_coverage(course, monkeypatch):
    assert course.get("/api/dataset/coverage").json()["verified"]
    roster = course.get("/api/baseline/progress").json()
    assert not roster["scope_ready"] and {r["model_id"] for r in roster["models"]} == set(registry.BASELINE_IDS)
    ids = batch(course, "历史")
    params = [("run_id", rid) for rid in ids]
    assert course.get("/api/baseline/progress", params=params).json()["scope_ready"]
    assert course.get("/api/task1/progress", params=params).status_code == 409
    assert all(api.store.get_run(rid)["letter_only"] for rid in ids)
    assert course.get("/api/comparisons", params=params).status_code == 200
    body = {"run_ids": ids, "stage": "baseline"}
    partial = course.post("/api/course/report", json=body).json()
    assert not partial["class_ready"] and partial["coverage"]["subjects"][1]["missing"] == 1
    ids.extend(batch(course, "数学"))
    monkeypatch.setattr(db_repo, "load_from_db", lambda: pytest.fail("历史汇总不得重新取题"))
    result = course.post("/api/course/report", json=body).json()
    assert result["class_ready"] and result["coverage"]["verified"]
    assert [r["score"] for r in result["results"]] == [0.5, 0.25]
    assert result["common_wrong_count"] == 1 and result["mixed_correctness_count"] == 1
    assert result["subjects"][0]["common_wrong_examples"][0]["question_id"] == "h1"
    assert result["disagreement_count"] == 1 and result["results"][0]["invalid"] == 1
    response = course.post("/api/course/export", json=body)
    rows = list(csv.DictReader(io.StringIO(response.text.lstrip("\ufeff"))))
    assert len(rows) == 6 and rows[0]["score"] == "0.5" and rows[0]["class_ready"] == "True"
    assert {r["run_id"] for r in rows[2:]} == set(ids)
    monkeypatch.delenv("BENCHMARK_CLASS_MANIFEST")
    assert course.post("/api/course/report", json=body).json()["coverage"]["reason"] == "no_manifest"


def test_task1_reporting_and_scale(course):
    models = [m["id"] for m in registry.list_models() if m.get("task") == "task1"]
    ids = batch(course, "math", models) + batch(course, "history", models)
    body = {"stage": "task1", "run_ids": ids}
    report = course.post("/api/course/report", json=body).json()
    assert report["class_ready"] and len(report["results"]) == 10
    assert [r["parameters_b"] for r in report["qwen_scale"]] == [0.8, 2, 4, 9, 27]
    assert report["qwen_scale"][0]["delta_pp"] is None
    assert report["qwen_scale"][1]["delta_pp"] == 0
    api.store.update_run(ids[-1], deployment={})
    assert not course.post("/api/course/report", json=body).json()["class_ready"]


def test_mismatched_tasks_rejected(course, monkeypatch):
    def post(ids):
        return course.post("/api/course/report", json={"stage": "baseline", "run_ids": ids})
    ids = batch(course, "history")
    assert post(ids[:1] * 2).status_code == 409
    assert post(ids + ["missing"]).status_code == 404
    assert post(batch(course, "history", sample_size=1)).status_code == 409
    assert post(ids + batch(course, "math")[:1]).status_code == 409
    monkeypatch.setenv("BENCHMARK_DATASET_VERSION", "class-2")
    assert post(ids + batch(course, "math")).status_code == 409
    assert course.get("/api/dataset/coverage").json()["reason"] == "version_mismatch"
    api.store.update_run(ids[1], protocol_id="other")
    assert post(ids).status_code == 409


def test_manifest_no_false_positive(course, tmp_path, monkeypatch):
    data = coverage.load_manifest()
    altered = coverage.audit(data, "class-1", {"math": ["m1"], "history": ["h1", "h2", "other"]})
    assert not altered["verified"] and altered["subjects"][0]["unexpected"] == 1
    assert altered["subjects"][0]["groups"][1]["missing"] == 1
    path = tmp_path / "bad.json"
    monkeypatch.setenv("BENCHMARK_CLASS_MANIFEST", str(path))
    for invalid in ('{}', '{"version":"v","subjects":{"a":{"g":["1","1"]}}}',
                    '{"version":"v","subjects":{"a":{"g":["1"],"g":["2"]}}}'):
        path.write_text(invalid)
        assert course.get("/api/dataset/coverage").status_code == 503


def test_exact_statistics():
    for b, c in [(0, 0), (1, 5), (5, 5), (105, 222), (500, 511)]:
        ref = sum(comb(b + c, i) for i in range(min(b, c) + 1)) / (2 ** (b + c))
        assert stats.mcnemar(b, c) == round(min(1.0, 2 * ref), 6)


def test_dynamic_subjects_and_replay(course, monkeypatch):
    class Connection:
        def execute(self, query):
            return self

        def fetchall(self):
            return [{"subject": "math", "total": 4}, {"subject": "other_code", "total": 2}]

    monkeypatch.setattr(db_repo, "connection", lambda **kw: nullcontext(Connection()))
    monkeypatch.setattr(db_repo, "_stats_by_sql", lambda conn: {"math": 1, "other_code": 2})
    subjects = {s["code"]: s for s in db_repo.subject_stats(use_cache=False)}
    assert subjects["math"]["name"] == "数学" and subjects["math"]["excluded"] == 3
    assert subjects["other_code"]["answerable"] == 2
    monkeypatch.setattr(runner, "subject_stats", lambda: list(subjects.values()))
    monkeypatch.setattr(runner, "load_from_db", lambda **kw: [
        Question("x", "other_code", "题目", {"A": "a", "B": "b"}, "A")])
    ids = batch(course, "other_code")
    assert api.store.get_run(ids[1])["subject_code"] == "other_code"
    assert course.get("/api/runs").json()["total"] == 2
    assert api.store.get_run(ids[1])["subject"] == "other_code"


def test_coverage_cannot_hide_repeated_detail(course):
    ids = batch(course, "history")
    run = api.store.get_snapshot(ids[0])
    run["items"][0]["question_id"] = run["items"][1]["question_id"]
    assert api.manager._summarize(ids[0], run)["comparison"]["reason"] == "question_mismatch"

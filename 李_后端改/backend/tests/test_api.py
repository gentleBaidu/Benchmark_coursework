# -*- coding: utf-8 -*-
"""接口与任务流程测试：不连数据库、不调真实模型，全部用假数据 + Mock。

运行：python -m pytest 后端核心/代码/tests -q
"""
import csv
import io
import json
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from backend import api, registry, runner
from backend.models import Question
from backend.store import LocalRunStore


def test_task1_model_handoff_and_full_paper(client, monkeypatch, tmp_path):
    from pathlib import Path

    configs = json.loads(Path(registry.CONFIG_PATH).read_text(encoding="utf-8"))
    task_models = [m for m in configs if m.get("task") == "task1"]
    assert len(task_models) == 10
    path = tmp_path / "models.json"
    for model in task_models:
        model.update(enabled=False, base_url="")
    path.write_text(json.dumps(configs), encoding="utf-8")
    monkeypatch.setattr(registry, "CONFIG_PATH", str(path))
    monkeypatch.setattr(registry, "_CACHE", {"mtime": None, "models": None})
    public = client.get("/api/models").json()["models"]
    assert len([m for m in public if m.get("task") == "task1" and m.get("disabled_reason")]) == 10
    first = task_models[0]["id"]
    assert client.post(f"/api/models/{first}/probe").status_code == 400
    assert client.post("/api/models/mock/probe").status_code == 400
    assert client.post("/api/models/unknown/probe").status_code == 404

    requests = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization"), payload))
            if self.headers.get("Authorization") != "Bearer test-only":
                self.send_error(401)
                return
            answer = "B" if "辛亥革命" in payload["messages"][1]["content"] else "A"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": answer}}]}).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for m in task_models:
            m.update(base_url=f"http://127.0.0.1:{server.server_port}/v1", model_name="deployed-" + m["id"],
                     api_key_env="MODEL_TEST_KEY", enabled=True, deployment={"kind": "local", "hardware": "simulator"})
            m["thinking_default"] = "disabled"
        task_models[0]["extra_body"] = {"reasoning_effort": "none"}
        task_models[1]["extra_body"] = {"thinking": {"type": "disabled"}}
        path.write_text(json.dumps(configs), encoding="utf-8")
        monkeypatch.setattr(registry, "_CACHE", {"mtime": None, "models": None})
        monkeypatch.delenv("MODEL_TEST_KEY", raising=False)
        assert client.post(f"/api/models/{first}/probe").status_code == 400
        monkeypatch.setenv("MODEL_TEST_KEY", "wrong")
        denied = client.post(f"/api/models/{first}/probe").json()
        assert denied["http_status"] == 401 and denied["error"] == "auth"
        monkeypatch.setenv("MODEL_TEST_KEY", "test-only")
        probe = client.post(f"/api/models/{first}/probe").json()
        assert probe["http_status"] == 200 and probe["valid_option"] and probe["answer"] == "B"
        assert probe["correct"] and probe["latency_ms"] >= 0 and probe["checked_at"]
        assert client.get("/api/runs").json()["total"] == 0
        ids = [m["id"] for m in task_models]
        body = {"subject": "history", "model_ids": ids, "full_dataset": True}
        assert client.post("/api/runs/batch", json={**body, "sample_size": 2}).status_code == 400
        loads = []
        def load_questions(**kwargs):
            loads.append(kwargs)
            return make_questions(3)
        monkeypatch.setattr(runner, "load_from_db", load_questions)
        batch = client.post("/api/runs/batch", json=body).json()
        assert not batch["errors"] and len(batch["runs"]) == 10
        run_ids = [r["run_id"] for r in batch["runs"]]
        for rid in run_ids:
            assert wait_run(client, rid)["done"] == 3
        comparison = client.get("/api/comparisons", params=[("run_id", rid) for rid in run_ids]).json()
        selected = [("run_id", rid) for rid in run_ids]
        progress = client.get("/api/task1/progress", params=selected).json()
        assert progress["scope_ready"] and progress["open_local_completed"] == 5 and progress["full_results"] == 10
        assert progress["qwen_sizes_completed"] == [0.8, 2, 4, 9, 27]
        assert progress["dataset"]["eligible"] == progress["dataset"]["selected"] == 3
        assert progress["dataset"]["mode"] == "full" and progress["dataset"]["subject"] == "history"
        for rid in run_ids:
            assert api.store.get_run(rid)["dataset"] == progress["dataset"]
        assert comparison["pairwise_basis"] == "whole_paper" and not comparison["disagreement_examples"]
        assert client.get("/api/task1/progress", params=selected[:-1]).json()["scope_ready"] is False
        assert client.get("/api/task1/progress", params=selected + selected[:1]).status_code == 409
        # 部署声明来自任务快照，清掉一次本地声明不能通过 5 个本地模型的要求。
        api.store.update_run(run_ids[-1], deployment={})
        progress = client.get("/api/task1/progress", params=selected).json()
        assert not progress["scope_ready"] and progress["open_local_completed"] == 4 and progress["full_results"] == 10
        assert len(loads) == 1 and len(comparison["results"]) == 10
        report = client.get(f"/api/runs/{run_ids[0]}/report").json()
        assert report["model_parameters"] == {"reasoning_effort": "none"}
        assert report["protocol"]["effective_thinking"] == "disabled"
        assert all(row["total"] == 3 and row["score"] == 1 for row in comparison["results"])
        assert len(requests) == 32
        for url, auth, payload in requests[1:]:
            assert url == "/v1/chat/completions" and auth == "Bearer test-only"
            assert payload["stream"] is False and payload["temperature"] == 0 and payload["max_tokens"] == 16
            assert "answer" not in payload and "gold" not in payload
        assert {p["model"] for _, _, p in requests} == {m["model_name"] for m in task_models}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def make_questions(n=20):
    return [
        Question(id=f"history:{i}", subject="历史", stem=f"测试题干{i}",
                 options={"A": "选项A", "B": "选项B", "C": "选项C", "D": "选项D"},
                 answer="A")
        for i in range(1, n + 1)
    ]


@pytest.fixture
def client(tmp_path, monkeypatch):
    questions = make_questions()
    store = LocalRunStore(str(tmp_path))
    monkeypatch.setattr(api, "store", store)
    monkeypatch.setattr(api, "manager", runner.RunManager(store))
    monkeypatch.setattr(api, "subject_stats", lambda: [
        {"code": "history", "name": "历史", "total": 20, "answerable": 20, "difficulties": []},
    ])
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: questions)
    with TestClient(api.app) as c:
        yield c


def wait_run(client, run_id, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] not in ("pending", "running", "cancelling"):
            return run
        time.sleep(0.05)
    raise AssertionError("任务超时未结束")


def test_subjects_and_models(client):
    r = client.get("/api/subjects")
    assert r.status_code == 200
    subjects = r.json()["subjects"]
    assert subjects[0]["code"] == "history"
    assert subjects[0]["answerable"] == 20

    r = client.get("/api/models")
    assert r.status_code == 200
    ids = [m["id"] for m in r.json()["models"]]
    assert "mock" in ids


def test_task1_coverage_comparison_and_export(client, monkeypatch):
    from backend import stats

    roster = [dict(registry.get_model(mid), enabled=True, base_url="http://fixture.invalid/v1")
              for mid in ("qwen3.5-2b", "minicpm4-8b")]
    monkeypatch.setattr(registry, "_load", lambda: roster)
    monkeypatch.setenv("BENCHMARK_DATASET_VERSION", "class-fixture-v1")
    monkeypatch.setattr(runner, "load_from_db", lambda **kw: make_questions(4))

    def answer(request, timeout):
        body = json.loads(request.data)
        qwen = body["model"] == roster[0]["model_name"]
        text = ("A or B" if "测试题干2" in body["messages"][1]["content"] else "B") if qwen else "A"
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": text}}]}).encode())

    monkeypatch.setattr("backend.model_client.urllib.request.urlopen", answer)
    first, second = [m["id"] for m in roster]
    def start(mid, **kw):
        res = client.post("/api/runs", json={"subject": "history", "benchmark": True, "model_id": mid, **kw})
        assert res.status_code == 202, res.text
        rid = res.json()["run_id"]
        wait_run(client, rid)
        return rid

    a = start(first, sample_size=2, seed=4)
    monkeypatch.setenv("BENCHMARK_DATASET_VERSION", "later")
    b = start(second, replay_run_id=a)
    params = [("run_id", a), ("run_id", b)]
    progress = client.get("/api/task1/progress", params=params).json()
    assert progress["dataset"]["version"] == "class-fixture-v1"
    assert progress["dataset"]["selected"] == 2 and progress["dataset"]["eligible"] == 4
    assert progress["full_results"] == 0 and {row["reason"] for row in progress["models"]} == {"sample_only"}
    result = client.get("/api/comparisons", params=params).json()
    assert result["disagreement_count"] == 2 and len(result["disagreement_examples"]) == 2
    assert result["disagreement_examples"][0]["answers"][0]["error_type"] == "invalid_format"
    assert result["disagreement_examples"][0]["gold"] == "A"
    assert result["results"][1]["ci95"] == stats.wilson(0, 2)
    assert result["pairwise"][0]["n_common"] == 2 and result["pairwise"][0]["b_only_correct"] == 2
    exported = client.get("/api/comparisons/export", params=params)
    rows = list(csv.DictReader(io.StringIO(exported.text.lstrip("\ufeff"))))
    assert len(rows) == 2 and rows[0]["paper_id"] == result["paper_id"]
    assert rows[0]["dataset_version"] == "class-fixture-v1" and rows[0]["eligible_at_freeze"] == "4"

    other = start(second, full_dataset=True)
    assert client.get("/api/task1/progress", params=[("run_id", a), ("run_id", other)]).status_code == 409
    assert client.get("/api/task1/progress", params={"run_id": "missing"}).status_code == 404
    api.store.update_run(a, dataset=None)
    legacy = client.get("/api/task1/progress", params={"run_id": a}).json()
    assert legacy["models"][0]["reason"] == "unknown_scope"
    assert client.get("/api/task1/progress").json()["selected_runs"] == 0


def test_create_run_and_report(client):
    r = client.post("/api/runs", json={
        "model_id": "mock", "subject": "历史", "sample_size": 5, "thinking": True,
    })
    assert r.status_code == 202
    run_id = r.json()["run_id"]

    run = wait_run(client, run_id)
    assert run["status"] == "succeeded"
    assert run["total"] == 5 and run["done"] == 5
    assert run["thinking"] is True
    assert 0.0 <= run["accuracy"] <= 1.0

    report = client.get(f"/api/runs/{run_id}/report").json()
    assert report["is_final"] is True
    assert report["overall"]["scored"] == 5
    assert report["overall"]["correct"] == run["correct"]
    assert report["by_difficulty"] == []

    items = client.get(f"/api/runs/{run_id}/items", params={"size": 10}).json()
    assert items["total"] == 5
    first = items["items"][0]
    assert first["stem"].startswith("测试题干")
    assert set(first["options"]) == {"A", "B", "C", "D"}
    assert first["is_correct"] in (True, False)

    wrong = client.get(f"/api/runs/{run_id}/items",
                       params={"only_wrong": True}).json()
    assert wrong["total"] == 5 - run["correct"]

    listed = client.get("/api/runs").json()
    assert listed["total"] == 1
    assert listed["items"][0]["run_id"] == run_id


def test_validation_errors(client):
    r = client.post("/api/runs", json={"model_id": "mock", "subject": "历史", "sample_size": 999})
    assert r.status_code == 400

    r = client.post("/api/runs", json={"model_id": "nope", "subject": "历史", "sample_size": 3})
    assert r.status_code == 404

    r = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                       "sample_size": 3, "difficulty": "困难"})
    assert r.status_code == 400

    assert client.get("/api/runs/not_exist").status_code == 404


def test_queue_and_cancel(client, monkeypatch):
    """同一时刻只跑一个任务：第二个任务排队（pending），排队中的任务可立即取消。"""
    class SlowClient:
        name = "slow"

        def complete(self, prompt, meta=None):
            time.sleep(0.2)
            return {"text": "答案：A", "tokens_in": 1, "tokens_out": 1}

    monkeypatch.setattr(registry, "build_client", lambda *a, **k: SlowClient())

    r1 = client.post("/api/runs", json={"model_id": "mock", "subject": "历史", "sample_size": 20})
    assert r1.status_code == 202
    run_id = r1.json()["run_id"]

    r2 = client.post("/api/runs", json={"model_id": "mock", "subject": "历史", "sample_size": 5})
    assert r2.status_code == 202
    queued_id = r2.json()["run_id"]
    assert client.get(f"/api/runs/{queued_id}").json()["status"] == "pending"
    assert client.get(f"/api/runs/{queued_id}").json()["queue_position"] == 1
    assert client.get(f"/api/runs/{run_id}").json()["queue_position"] == 0

    assert client.post(f"/api/runs/{queued_id}/cancel").json()["status"] == "cancelled"
    assert client.get(f"/api/runs/{queued_id}").json()["status"] == "cancelled"

    r3 = client.post(f"/api/runs/{run_id}/cancel")
    assert r3.status_code == 200
    assert r3.json()["status"] == "cancelling"

    run = wait_run(client, run_id, timeout=10)
    assert run["status"] == "cancelled"
    assert run["done"] < 20          # 取消后不再跑完
    assert run["finished_at"]
    assert client.post(f"/api/runs/{run_id}/cancel").status_code == 409


def test_queue_full_rejects(client, monkeypatch):
    release = threading.Event()

    class WaitingClient:
        name = "waiting"

        def complete(self, prompt, meta=None):
            release.wait(3)
            return {"text": "A"}

    monkeypatch.setattr(registry, "build_client", lambda *a, **k: WaitingClient())
    monkeypatch.setattr(api, "manager", runner.RunManager(api.store, max_queue=2))
    try:
        for _ in range(2):
            assert client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                                  "sample_size": 1}).status_code == 202
        assert client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                              "sample_size": 1}).status_code == 409
    finally:
        release.set()


def test_strict_parse(client):
    from backend.evaluator import parse_answer
    assert parse_answer("答案：B") == ("B", "")            # 宽松
    assert parse_answer("答案：B", strict=True) == ("", "invalid_format")
    assert parse_answer("B", strict=True) == ("B", "")
    assert parse_answer("（C）", strict=True) == ("C", "")

    r = client.post("/api/runs", json={
        "model_id": "mock", "subject": "历史", "sample_size": 3, "strict": True,
    })
    assert r.status_code == 202
    run = wait_run(client, r.json()["run_id"])
    assert run["strict"] is True
    # Mock 输出“答案：X”，严格模式下全部判为无效，不当作答错
    assert run["done"] == 3 and run["invalid"] == 3
    assert run["correct"] == 0 and run["accuracy"] == 0 and run["valid_accuracy"] is None


def test_fail_stale(tmp_path):
    store = LocalRunStore(str(tmp_path))
    store.create_run({"run_id": "r_test", "status": "running", "total": 1, "done": 0})
    assert store.fail_stale() == 1
    run = store.get_run("r_test")
    assert run["status"] == "failed"
    assert "重启" in run["error_msg"]


def test_replay_uses_saved_question_snapshot(tmp_path, monkeypatch):
    store = LocalRunStore(str(tmp_path))
    manager = runner.RunManager(store)
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: make_questions())
    run_id = manager.create("mock", "历史", 3)["run_id"]
    wait_for_manager(store, run_id)
    original = store.get_run(run_id)

    def unavailable(**kwargs):
        raise RuntimeError("题库已离线")

    monkeypatch.setattr(runner, "load_from_db", unavailable)
    replay_id = manager.create("mock", "history", None, replay_run_id=run_id)["run_id"]
    wait_for_manager(store, replay_id)
    replay = store.get_run(replay_id)
    assert replay["_questions"] == original["_questions"]
    assert replay["replay_run_id"] == run_id
    assert replay["model_version"] == "mock"
    assert replay["status"] == "succeeded"


def wait_for_manager(store, run_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if store.get_run(run_id)["status"] in ("succeeded", "failed", "cancelled"):
            return
        time.sleep(0.01)
    pytest.fail("任务未结束")


def test_model_errors_do_not_make_successful_run(tmp_path, monkeypatch):
    class FailingClient:
        def complete(self, prompt, meta=None):
            raise RuntimeError("模型故障")

    store = LocalRunStore(str(tmp_path))
    manager = runner.RunManager(store)
    monkeypatch.setattr(registry, "build_client", lambda *a: FailingClient())
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: make_questions())
    run_id = manager.create("mock", "历史", 3)["run_id"]
    wait_for_manager(store, run_id)
    assert store.get_run(run_id)["status"] == "failed"
    overall = manager.report(run_id)["overall"]
    assert overall["done"] == overall["api_error"] == 3
    assert overall["valid_response_rate"] == 0
    assert overall["accuracy_including_invalid"] is None


def test_grading_rejects_ambiguous_and_missing_options():
    from backend.evaluator import evaluate_one

    class ReplyClient:
        def __init__(self, reply):
            self.reply = reply

        def complete(self, prompt, meta=None):
            return {"text": self.reply}

    question = make_questions(1)[0]
    for reply in ("答案：A或B", "你可以选Apple", "Z", "我不能确定是不是 A", "A 不正确", "A、A"):
        result = evaluate_one(ReplyClient(reply), question)
        assert result["error_type"] == "invalid_format"
        assert result["is_correct"] is None
    assert evaluate_one(ReplyClient("答案：A，因为 B 不符合题意"), question)["is_correct"]
    assert evaluate_one(ReplyClient("（Ａ）"), question, strict=True)["is_correct"]


def test_simultaneous_creation_queues_and_runs_sequentially(tmp_path, monkeypatch):
    """并发创建多个任务：全部入队，但同一时刻只有一个在执行。"""
    store = LocalRunStore(str(tmp_path))
    manager = runner.RunManager(store)
    active, max_active = [], []
    lock = threading.Lock()

    def load_questions(**kwargs):
        return make_questions(2)

    class Client:
        name = "mock"

        def complete(self, prompt, meta=None):
            with lock:
                active.append(1)
                max_active.append(len(active))
            time.sleep(0.05)
            with lock:
                active.pop()
            return {"text": "答案：A", "tokens_in": 1, "tokens_out": 1}

    monkeypatch.setattr(runner, "load_from_db", load_questions)
    monkeypatch.setattr(registry, "build_client", lambda *args: Client())
    with ThreadPoolExecutor(max_workers=3) as pool:
        requests = [pool.submit(manager.create, "mock", "历史", 2, concurrency=1) for _ in range(3)]
        admitted = [request.result(timeout=5)["run_id"] for request in requests]
    assert len(set(admitted)) == 3
    assert store.list_runs()[0] == 3
    for run_id in admitted:
        wait_for_manager(store, run_id)
    assert max(max_active) == 1            # 从未并发执行两个任务
    assert all(store.get_run(run_id)["status"] == "succeeded" for run_id in admitted)


def test_benchmark_http_comparison_and_partial_retry(client, monkeypatch):
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    # 本用例构造的 qwen3 结果有 1/3 被截断，这里放宽阈值以继续验证对比流程；阈值规则见下一个用例
    monkeypatch.setenv("BENCHMARK_MAX_TRUNCATED_RATE", "1.0")
    attempts = []
    fail_remote_question = True

    def model_response(request, timeout):
        payload = json.loads(request.data)
        attempts.append(payload)
        remote = payload["model"] == registry.get_model("glm-4-plus")["model_name"]
        prompt = payload["messages"][1]["content"]
        if remote and "测试题干2\n" in prompt and fail_remote_question:
            raise urllib.error.HTTPError(request.full_url, 403, "test error", {}, io.BytesIO(b""))
        truncated = not remote and "测试题干2\n" in prompt
        body = {"choices": [{"message": {"content": "A"},
                             "finish_reason": "length" if truncated else "stop"}]}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr("backend.model_client.urllib.request.urlopen", model_response)

    def start(**payload):
        response = client.post("/api/runs", json={"subject": "history", **payload})
        assert response.status_code == 202, response.json()
        run_id = response.json()["run_id"]
        wait_run(client, run_id)
        return run_id

    def report(run_id):
        return client.get(f"/api/runs/{run_id}/report").json()

    def comparison(first, second):
        return client.get("/api/comparisons", params=[("run_id", first), ("run_id", second)])

    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: make_questions(3))
    original = start(model_id="glm-4-plus", benchmark=True, sample_size=3)
    initial = report(original)
    assert initial["comparison"]["reason"] == "api_errors"
    assert initial["comparison"]["can_retry"] is True
    assert initial["comparison"]["score"] is None
    assert initial["overall"]["accuracy"] == 0.6667
    assert initial["overall"]["valid_accuracy"] == 1.0
    assert client.post("/api/runs", json={
        "subject": "history", "model_id": "glm-4-plus", "replay_run_id": original,
        "retry_failed": True, "temperature": 0.5,
    }).status_code == 400

    fail_remote_question = False
    before_retry = len(attempts)
    retried = start(model_id="glm-4-plus", replay_run_id=original, retry_failed=True)
    assert len(attempts) == before_retry + 1
    assert report(original)["comparison"]["score"] is None
    assert report(retried)["comparison"]["score"] == 1

    local = start(model_id="qwen3-1.7b", replay_run_id=original)
    assert report(local)["overall"]["truncated"] == 1
    assert report(local)["comparison"]["score"] == 0.6667
    items = client.get(f"/api/runs/{local}/items").json()["items"]
    assert sum(item["output_truncated"] for item in items) == 1
    assert comparison(original, local).status_code == 409
    ranked = comparison(local, retried)
    assert ranked.status_code == 200
    first, second = ranked.json()["results"]
    assert (first["run_id"], second["run_id"]) == (retried, local)
    assert (first["valid_response_rate"], first["invalid"], first["truncated"]) == (1.0, 0, 0)
    assert (second["valid_response_rate"], second["invalid"], second["truncated"]) == (0.6667, 1, 1)
    changed = start(model_id="glm-4-plus", replay_run_id=original, temperature=0.5)
    assert comparison(changed, retried).status_code == 409
    pair, = ranked.json()["pairwise"]
    assert {pair["run_id_a"], pair["run_id_b"]} == {retried, local}
    assert pair["n_common"] == 2 and pair["p_value"] == 1
    assert ranked.json()["results"][0]["ci95"] is not None


def _fake_openai(monkeypatch, reply_for):
    """把模型 HTTP 调用替换成按题干返回固定回复的假接口。reply_for(prompt) -> dict 响应体。"""
    calls = []

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data)
        calls.append(payload)
        prompt = payload["messages"][1]["content"]
        return io.BytesIO(json.dumps(reply_for(prompt)).encode())

    monkeypatch.setattr("backend.model_client.urllib.request.urlopen", fake_urlopen)
    return calls


def test_truncated_run_is_not_eligible(client, monkeypatch):
    """截断率超过阈值的任务不能进入正式对比，并给出可操作的提示。"""
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    monkeypatch.delenv("BENCHMARK_MAX_TRUNCATED_RATE", raising=False)

    def reply_for(prompt):
        return {"choices": [{"message": {"content": "" if "测试题干" in prompt and prompt.count("\n") else "A"},
                             "finish_reason": "length"}]}

    _fake_openai(monkeypatch, reply_for)
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: make_questions(4))
    response = client.post("/api/runs", json={"model_id": "glm-4-plus", "subject": "历史",
                                              "benchmark": True, "sample_size": 4})
    run_id = response.json()["run_id"]
    run = wait_run(client, run_id)
    assert run["status"] == "succeeded"
    report = client.get(f"/api/runs/{run_id}/report").json()
    assert report["comparison"]["reason"] == "truncated"
    assert report["comparison"]["score"] is None
    assert report["overall"]["truncated_rate"] == 1.0
    items = client.get(f"/api/runs/{run_id}/items", params={"filter": "truncated"}).json()
    assert items["total"] == 4 and all(item["output_truncated"] for item in items["items"])


def test_seed_gives_same_paper_and_batch_creates_runs(client, monkeypatch):
    questions = make_questions(30)
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: questions)
    first = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                           "sample_size": 10, "seed": 7}).json()["run_id"]
    second = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                            "sample_size": 10, "seed": 7}).json()["run_id"]
    other = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                           "sample_size": 10, "seed": 8}).json()["run_id"]
    for run_id in (first, second, other):
        wait_run(client, run_id)
    assert client.get(f"/api/runs/{first}/report").json()["comparison"]["paper_id"] == \
        client.get(f"/api/runs/{second}/report").json()["comparison"]["paper_id"]
    assert client.get(f"/api/runs/{other}/report").json()["comparison"]["paper_id"] != \
        client.get(f"/api/runs/{first}/report").json()["comparison"]["paper_id"]

    shuffled = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                              "sample_size": 5, "seed": 7,
                                              "shuffle_options": True}).json()["run_id"]
    run = wait_run(client, shuffled)
    report = client.get(f"/api/runs/{shuffled}/report").json()
    assert run["option_order"] == "shuffled" and report["protocol"]["option_order"] == "shuffled"
    # 乱序只改选项位置，不改题目集合：paper_id 因选项内容顺序变化而不同，但题号一致
    stored = api.store.get_run(shuffled)
    assert stored["_question_ids"] == sorted(q["id"] for q in stored["_questions"])
    for question in stored["_questions"]:
        assert sorted(question["options"].values()) == sorted(
            next(q for q in questions if q.id == question["id"]).options.values())
        assert question["answer"] in question["options"]


def test_batch_creates_one_paper_for_many_models(client, monkeypatch):
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    _fake_openai(monkeypatch, lambda prompt: {"choices": [{"message": {"content": "B"}}]})
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: make_questions(3))
    response = client.post("/api/runs/batch", json={"model_ids": ["glm-4-plus", "mock"],
                                                    "subject": "历史", "sample_size": 3, "benchmark": False})
    assert response.status_code == 202, response.json()
    body = response.json()
    assert len(body["runs"]) == 2 and body["errors"] == []
    for run in body["runs"]:
        wait_run(client, run["run_id"])
    reports = [client.get(f"/api/runs/{run['run_id']}/report").json() for run in body["runs"]]
    assert reports[0]["comparison"]["paper_id"] == reports[1]["comparison"]["paper_id"]
    assert all(report["comparison"]["reason"] == "not_benchmark" for report in reports)

    bad = client.post("/api/runs/batch", json={"model_ids": ["nope"], "subject": "历史", "sample_size": 3})
    assert bad.status_code == 404


def test_retry_that_fails_everything_marks_run_failed(client, monkeypatch):
    """补测时本次执行的题全部接口失败：任务必须是 failed，而不是 succeeded。"""
    class FlakyClient:
        name = "flaky"
        fail = False

        def complete(self, prompt, meta=None):
            if FlakyClient.fail or meta["id"].endswith(("1", "2")):
                raise RuntimeError("[server] 模拟故障")
            return {"text": "答案：A", "tokens_in": 1, "tokens_out": 1}

    monkeypatch.setattr(registry, "build_client", lambda *a, **k: FlakyClient())
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: make_questions(4))
    original = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                              "sample_size": 4}).json()["run_id"]
    wait_run(client, original)
    assert api.store.get_run(original)["api_error"] == 2

    FlakyClient.fail = True
    retried = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                             "replay_run_id": original, "retry_failed": True}).json()["run_id"]
    run = wait_run(client, retried)
    assert run["status"] == "failed"
    assert "全部失败" in run["error_msg"]
    assert run["api_error"] == 2 and run["done"] == 4
    assert run["resumable"] is False        # 已全部处理完，只是有接口错误，走补测


def test_export_endpoints(client, monkeypatch):
    run_id = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                            "sample_size": 3}).json()["run_id"]
    wait_run(client, run_id)
    csv_body = client.get(f"/api/runs/{run_id}/export").text
    assert csv_body.startswith("\ufeffquestion_id,subject,stem,options")
    assert len(list(csv.DictReader(io.StringIO(csv_body.lstrip("\ufeff"))))) == 3
    jsonl = client.get(f"/api/runs/{run_id}/export", params={"fmt": "jsonl"}).text
    assert len(jsonl.strip().splitlines()) == 3
    assert client.get(f"/api/runs/{run_id}/export", params={"fmt": "xlsx"}).status_code == 422

    _fake_openai(monkeypatch, lambda _: {"choices": [{"message": {"content": "A"}}]})
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    other = client.post("/api/runs", json={"model_id": "glm-4-plus", "subject": "历史", "sample_size": 3,
                                           "replay_run_id": run_id, "benchmark": True}).json()["run_id"]
    wait_run(client, other)
    first = client.post("/api/runs", json={"model_id": "qwen3-1.7b", "subject": "历史", "sample_size": 3,
                                           "replay_run_id": run_id, "benchmark": True}).json()["run_id"]
    wait_run(client, first)
    exported = client.get("/api/comparisons/export", params=[("run_id", first), ("run_id", other)])
    assert exported.status_code == 200, exported.text
    assert exported.text.lstrip("\ufeff").startswith("rank,model_name")
    assert len(exported.text.strip().splitlines()) == 3


def test_regrade_reports_difference_without_mutating(client, monkeypatch):
    class VerboseClient:
        name = "verbose"

        def complete(self, prompt, meta=None):
            return {"text": "【答案】**A**", "tokens_in": 1, "tokens_out": 1}

    monkeypatch.setattr(registry, "build_client", lambda *a, **k: VerboseClient())
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: make_questions(3))
    run_id = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                            "sample_size": 3}).json()["run_id"]
    wait_run(client, run_id)
    assert client.get(f"/api/runs/{run_id}").json()["correct"] == 3
    # 人为把原始输出改回旧口径无法解析的记录，模拟"旧版本判分"的历史任务
    snapshot = api.store.get_snapshot(run_id)
    for item in snapshot["items"]:
        item.update(pred="", is_correct=None, error_type="invalid_format")
    snapshot["run"].update(correct=0, invalid=3, api_error=0)
    # 旧版历史任务把明细内嵌在单个 JSON 文件里。
    run_id = "r_legacy_regrade"
    snapshot["run"]["run_id"] = run_id
    with open(api.store._path(run_id), "w", encoding="utf-8") as f:
        json.dump(snapshot, f)
    result = client.get(f"/api/runs/{run_id}/regrade").json()
    assert result["changed"] == 3
    assert result["before"]["accuracy"] == 0 and result["after"]["accuracy"] == 1.0
    assert result["before"]["valid_accuracy"] is None and result["after"]["valid_accuracy"] == 1.0
    assert result["grading_version_current"] == "single-choice-v3"
    assert client.get(f"/api/runs/{run_id}/items").json()["items"][0]["is_correct"] is None


def test_items_filter_matches_wrong_only(client, monkeypatch):
    class Client:
        name = "half"

        def complete(self, prompt, meta=None):
            meta = meta or {}
            if meta["id"].endswith(("1", "2")):
                return {"text": "我不知道"}
            return {"text": "答案：" + ("A" if meta["id"].endswith("3") else "B")}

    monkeypatch.setattr(registry, "build_client", lambda *a, **k: Client())
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: make_questions(4))
    run_id = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                            "sample_size": 4}).json()["run_id"]
    run = wait_run(client, run_id)
    assert (run["done"], run["invalid"], run["correct"]) == (4, 2, 1)
    legacy = client.get(f"/api/runs/{run_id}/items", params={"only_wrong": True}).json()
    assert legacy["total"] == 1 and legacy["filter"] == "wrong"
    invalid = client.get(f"/api/runs/{run_id}/items", params={"filter": "invalid"}).json()
    assert invalid["total"] == 2 and all(item["error_type"] == "invalid_format" for item in invalid["items"])
    assert client.get(f"/api/runs/{run_id}/items", params={"filter": "everything"}).status_code == 422


def test_delete_health_token_and_list_status(client, monkeypatch):
    run_id = client.post("/api/runs", json={"model_id": "mock", "subject": "历史",
                                            "sample_size": 2}).json()["run_id"]
    wait_run(client, run_id)
    health = client.get("/api/health").json()
    assert health["storage"]["status"] == "ok" and health["scheduler"]["running_run_id"] is None
    assert "mock" in health["models"]["usable"] and health["models"]["config_error"] == ""

    assert client.delete(f"/api/runs/{run_id}").json()["deleted"] is True
    assert client.get(f"/api/runs/{run_id}").status_code == 404
    assert client.get("/api/runs", params={"status": "bogus"}).status_code == 422
    assert client.get("/api/runs", params={"status": "succeeded"}).json()["total"] == 0

    monkeypatch.setenv("BENCHMARK_API_TOKEN", "secret")
    assert client.get("/api/runs").status_code == 401
    assert client.get("/api/runs", headers={"X-API-Token": "secret"}).status_code == 200
    assert client.get("/api/health").status_code == 200


def test_grading_affects_comparability(client):
    """判分版本是评测协议的一部分：旧口径任务不能和新口径任务直接对比。"""
    questions = make_questions(2)
    old = {"run_id": "r_old", "model_id": "mock", "model_name": "Mock", "subject": "历史",
           "subject_code": "history", "sample_size": 2, "total": 2, "status": "succeeded",
           "benchmark": True, "strict": True, "temperature": 0.1, "grading_version": "single-choice-v2",
           "prompt_version": "v1", "paper_id": "p", "protocol_id": "old-protocol", "done": 2,
           "correct": 2, "invalid": 0, "api_error": 0, "tokens_in": 0, "tokens_out": 0,
           "created_at": "2026-01-01T00:00:00+08:00", "finished_at": "2026-01-01T00:00:01+08:00",
           "_questions": [q.__dict__ for q in questions]}
    api.store.create_run(old)
    for question in questions:
        api.store.add_item("r_old", {"question_id": question.id, "is_correct": True, "error_type": "",
                                     "latency_ms": 1, "tokens_in": 1, "tokens_out": 1,
                                     "pred": question.answer, "gold": question.answer,
                                     "raw_output": question.answer, "options": question.options,
                                     "stem": question.stem})
    new_id = client.post("/api/runs", json={"model_id": "mock", "subject": "历史", "sample_size": 2,
                                            "benchmark": False, "strict": True}).json()["run_id"]
    wait_run(client, new_id)
    new = api.store.get_run(new_id)
    new.update(benchmark=True, paper_id="p")
    api.store.update_run(new_id, benchmark=True, paper_id="p")
    response = client.get("/api/comparisons", params=[("run_id", "r_old"), ("run_id", new_id)])
    assert response.status_code == 409
    assert "相同的题集和评测设置" in response.json()["detail"]


def test_cancel_drains_started_calls_and_saves_terminal_state(tmp_path, monkeypatch):
    ready = threading.Barrier(3, timeout=5)
    release = threading.Event()
    terminal_writes = []
    class SlowClient:
        name = "test-service"
        def complete(self, prompt, meta=None):
            ready.wait()
            assert release.wait(5)
            return {"text": "A"}

    class Store(LocalRunStore):
        def update_run(self, run_id, **fields):
            if fields.get("finished_at"):
                terminal_writes.append(dict(fields))
                if len(terminal_writes) == 1:
                    raise OSError("temporary failure")
            super().update_run(run_id, **fields)

    store = Store(str(tmp_path))
    manager = runner.RunManager(store)
    monkeypatch.setattr(registry, "build_client", lambda *args: SlowClient())
    monkeypatch.setattr(runner, "load_from_db", lambda **kw: make_questions(4))
    rid = manager.create("mock", "history", 4, concurrency=2)["run_id"]
    try:
        ready.wait()
        assert manager.cancel(rid) == "cancelling"
    finally:
        release.set()
    wait_for_manager(store, rid)
    assert terminal_writes[0] == terminal_writes[1]
    assert store.get_run(rid)["status"] == "cancelled"
    assert store.get_run(rid)["done"] == len(store.get_items(rid)) == 2


def test_task1_answer_and_report_denominators():
    from backend import evaluator, stats

    q = make_questions(1)[0]
    assert q.is_answerable
    q.options["B"] = "  "
    assert not q.is_answerable
    q.options["B"], q.stem = "乙", " "
    assert not q.is_answerable
    for text in ("A\nB", "答案：A", "A.", "a"):
        assert evaluator.parse_answer_detail(text, strict=True, letter_only=True)[1] == "invalid_format"
    rows = [{"is_correct": True, "latency_ms": 5},
            {"is_correct": None, "latency_ms": 15, "error_type": "api_error", "error_msg": "[timeout] timeout"}]
    overall = stats.overall(rows, {"total": 4, "started_at": "2026-12-01T10:00:00+08:00",
                                   "finished_at": "2026-12-01T10:00:02+08:00"})
    assert overall["valid_over_total"] == overall["accuracy_over_total"] == overall["timeout_rate"] == 0.25
    assert overall["p50_latency_ms"] == 10 and overall["elapsed_seconds"] == 2


def test_postgres_replay_loads_question_snapshot(monkeypatch):
    from contextlib import contextmanager
    from backend import db_store

    question_ids = ["history:1"]
    paper = [vars(make_questions(1)[0])]
    class Connection:
        def execute(self, sql, params):
            assert params == ("r_paper",)
            row = {key: 0 for key in db_store._RUN_COLUMNS}
            row.update(id="r_paper", subject="history", model_code="qwen", model_display_name="Qwen",
                       question_ids=question_ids, progress_total=1, sample_size=1, prompt_version="v1",
                       status="pending", created_at=None, started_at=None, finished_at=None,
                       params={} if "params - '_questions'" in sql else {"_questions": paper})
            self.row = row
            return self
        def fetchone(self):
            return self.row

    @contextmanager
    def transaction(**kwargs):
        yield Connection()

    store = db_store.DbRunStore()
    monkeypatch.setattr(store, "_transaction", transaction)
    assert "_questions" not in store.get_run("r_paper")
    assert store.get_paper_run("r_paper")["_questions"] == paper


def test_postgres_insert_preserves_task1_metadata(client, monkeypatch):
    from contextlib import contextmanager
    from unittest.mock import Mock
    from backend.db_store import DbRunStore

    rid = client.post("/api/runs", json={"model_id": "mock", "subject": "history",
                                         "full_dataset": True}).json()["run_id"]
    wait_run(client, rid)
    run = api.store.get_paper_run(rid)
    run.update(task1_group="open_local", parameters_b=8, deployment={"kind": "local"})
    conn = Mock()
    @contextmanager
    def transaction(*, read_only):
        assert not read_only
        yield conn

    store = DbRunStore()
    monkeypatch.setattr(store, "_transaction", transaction)
    store.create_run(run)
    insert, args = conn.execute.call_args.args
    assert "INSERT INTO public.eval_runs" in insert
    params = args[6].obj
    assert params["dataset"] == run["dataset"]
    assert params["task1_group"] == "open_local" and params["parameters_b"] == 8
    assert params["deployment"] == {"kind": "local"}

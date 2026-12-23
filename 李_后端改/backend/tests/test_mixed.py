from dataclasses import asdict
from backend import api, bank, runner, stats, submission
from backend.models import Question
from backend.evaluator import evaluate_one
from test_api import client, wait_run


def paper():
    opts = dict(A="一", B="二", C="三")
    return [Question("1", "数学", "选一项", opts, "A", "单选题"),
            Question("2", "数学", "选多项", opts, "AC", "多选题"),
            Question("3", "数学", "按顺序填空", {}, '["1/2", "2"]', "填空题",
                     accepted=[["1/2", "0.5"], ["2"]], review=True)]


def grade(q, text):
    class Client:
        def complete(self, prompt, meta):
            assert "answer" not in meta and "accepted" not in meta
            return {"text": text}
    return evaluate_one(Client(), q, strict=True)


def test_sets_and_ordered_blanks():
    single, multi, fill = paper()
    assert grade(single, "AC")["is_correct"] is None
    assert grade(multi, '["C","A"]')["is_correct"]
    assert grade(multi, "A")["is_correct"] is False
    assert grade(multi, "ABC")["is_correct"] is False
    assert grade(multi, "D")["is_correct"] is None
    assert grade(fill, '[" ０.５ ", "2"]')["is_correct"]
    assert grade(fill, '["2", "1/2"]')["is_correct"] is False
    assert grade(fill, '["1/2"]')["is_correct"] is None


def test_scope_sql_uses_test_split_and_keeps_review_ids():
    """取题与学科统计必须绑定同一分区，保留待复核填空题。"""
    captured = []

    class Conn:
        def execute(self, sql, params=None):
            captured.append((" ".join(sql.split()), params))
            return iter([])

    bank.load(Conn())
    bank.counts_by_subject(Conn())
    for sql, params in captured:
        assert "q.split = %s" in sql and params[0] == bank.SPLIT
        assert "s.id IS NOT NULL" not in sql
    assert "LEFT JOIN dataset.scoring_keys" in captured[0][0]
    captured.clear()
    bank.load(Conn(), "历史")
    assert captured[0][1] == [bank.SPLIT, "历史"]


def test_course_and_original_denominators():
    qs = paper()
    run = dict(_questions=[asdict(q) for q in qs], total=3, model_id="x", run_id="r")
    items = [grade(qs[0], "A"), grade(qs[1], "A")]
    data = submission.build(dict(run=run, items=items))
    assert data["predictions"][-1]["loss_reason"] == "not_attempted"
    assert data["summary"]["accuracy"] == .5
    assert data["summary"]["macro_by_type"] is None
    assert stats.overall(items, run)["accuracy"] == .3333


def test_mixed_api(client, monkeypatch):
    monkeypatch.setattr(runner, "UNIFIED", True)
    monkeypatch.setattr(runner, "load_from_db", lambda **kwargs: paper())
    rid = client.post("/api/runs", json=dict(subject="all", model_id="mock",
                      full_dataset=True, strict=True)).json()["run_id"]
    wait_run(client, rid)
    path = "/api/runs/" + rid
    data = client.get(path + "/predictions").json()
    assert data["summary"]["valid"] == 3 and len(data["review"]) == 1
    assert client.get(path + "/regrade").json()["changed"] == 0
    for kind, n in [("stability", 3), ("robustness", 1)]:
        result = client.post(path + "/experiments", json=dict(kind=kind, rounds=2)).json()
        assert result["sample_size"] == n
        child = result["run_ids"][1]
        wait_run(client, child)
        assert client.get("/api/experiments/" + child).json()["ready"]


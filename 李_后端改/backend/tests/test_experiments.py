import random
from collections import Counter

import pytest

from backend import experiments, stats, runner, api
from backend.model_client import MockClient
from test_api import client, make_questions, wait_run


def row(pred, gold="A"):
    return {"pred": pred, "is_correct": pred == gold if pred else None,
            "error_type": "" if pred else "invalid_format"}


def test_accuracy_denominators():
    items = [row("A"), row("B"), row(None), dict(row(None), error_type="api_error")]
    result = stats.overall(items, {"total": 5})
    assert result["wrong"] == result["invalid"] == result["api_error"] == result["unanswered"] == 1
    assert result["valid_accuracy"] == .5 and result["accuracy"] == .2
    assert result["final_accuracy"] is None
    assert stats.overall(items)["final_accuracy"] == .25


def test_inconsistent_and_invalid():
    paper = make_questions(4)
    rows = [{q.id: row(p) for q, p in zip(paper, seq)} for seq in
            (["A","B","A",None], ["A","B","C",None], ["A","B","A",None])]
    report = experiments.analyze(paper, rows, False, 1, 10)
    assert report["stable_wrong_rate"] == report["stable_correct_rate"] == .25
    assert report["unanimous_rate"] == .5
    assert report["mean_agreement"] == .6667
    assert report["valid_response_rate"] == .75


def test_mixed_and_duplicate_options():
    a, b = make_questions(2)
    a.options = {"A":"same", "B":"same"}
    assert experiments.rotate(a, 1).answer == "B"
    assert runner._shuffle_options(a, random.Random(4)).answer == "B"
    rows = [{a.id:row("A"), b.id:row("A")}, {a.id:row("B","B"), b.id:row("A","D")},
            {b.id:row(None)}, {b.id:row("B","B")}]
    r = experiments.analyze([a,b], rows, True, 1, 10)
    assert r["pairs"] == 4 and r["valid_pairs"] == 3
    assert r["accuracy_drop"] == r["content_consistency"] == r["robust_accuracy"] == .5
    assert r["items"][1]["original"] == ["A","B",None,"A"]
    assert r["valid_accuracy_drop"] == .3333


@pytest.mark.parametrize("kind,rounds", [("stability",5), ("robustness",4)])
def test_experiment_end_to_end(client, monkeypatch, kind, rounds):
    calls = Counter()
    def complete(self, prompt, meta):
        calls[meta["id"]] += 1
        return {"text":meta["answer"]}
    monkeypatch.setattr(MockClient, "complete", complete)
    source = client.post("/api/runs", json=dict(model_id="mock", subject="history", sample_size=8)).json()["run_id"]
    wait_run(client, source)
    url = f"/api/runs/{source}/experiments"
    assert client.post(url, json=dict(kind=kind, sample_size=9)).status_code == 400
    resp = client.post(url, json=dict(kind=kind, sample_size=4))
    assert resp.status_code == 202, resp.text
    data = resp.json()
    assert len(data["run_ids"]) == rounds
    assert data["additional_calls"] == (rounds-1)*4
    for rid in data["run_ids"][1:]:
        assert wait_run(client, rid)["status"] == "succeeded"
    assert sorted(calls.values()) == [1]*4 + [rounds]*4
    resp = client.get(f"/api/experiments/{rid}?page=2&size=2")
    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert result["ready"] and result["stable_correct_rate"] == 1
    assert len(result["items"]) == 2
    assert result["items"][0]["original"] == ["A"]*rounds
    if kind == "robustness":
        assert result["items"][0]["displayed"] == ["A","D","C","B"]
        assert result["accuracy_drop"] == 0 and result["content_consistency"] == 1
        assert all(p["chosen_rate"] == .25 for p in result["positions"])
    assert client.post(f"/api/runs/{rid}/experiments",json=dict(kind=kind)).status_code == 400
    assert client.get(f"/api/runs/{rid}/report").json()["comparison"]["eligible"] is False
    monkeypatch.setattr(api.manager, "max_queue", 1)
    assert client.post(url, json=dict(kind=kind)).status_code == 409

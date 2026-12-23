from dataclasses import asdict
import pytest
from backend import bank, official, submission, api
from backend.models import Question
from test_api import client


def fixture_run(monkeypatch):
    q = [Question("s","数学","单选",{"A":"甲","B":"乙"},"A","单选题",school_stage="初中"),
         Question("m","数学","多选",{"A":"甲","B":"乙"},"AB","多选题",school_stage="高中"),
         Question("f","数学","填空",{},'["1/2"]',"填空题",school_stage="初中",accepted=[["1/2","0.5"]])]
    raw = [asdict(x) for x in q]
    monkeypatch.setattr(official,"test_ids",lambda: set("smf"))
    monkeypatch.setattr(official,"EXPECTED",{x.qtype:1 for x in q})
    monkeypatch.setattr(official,"COUNT",3)
    return dict(_questions=raw,total=3,model_id="unit",model_version="v",run_id="unit-r1",
                paper_id=official.digest(raw),dataset={"split":"test"},protocol_id="p",
                benchmark=True,strict=True,letter_only=True,option_order="original",status="succeeded")


def test_course_ids():
    assert len(official.test_ids()) == 10000


def test_full_scope_and_no_change(monkeypatch):
    run=fixture_run(monkeypatch)
    official.check_run(run)
    for update in [dict(status="pending"),dict(dataset={"split":"dev"}),dict(model_id="mock"),
                   dict(strict=False),dict(option_order="shuffled"),dict(total=2)]:
        with pytest.raises(ValueError):
            official.export(dict(run=dict(run,**update),items=[]))
    run["_questions"][0]["answer"]="B"
    with pytest.raises(ValueError):
        official.check_run(run)


def test_export_audit_and_rejection(monkeypatch,client):
    run=fixture_run(monkeypatch)
    items=[dict(question_id=k,pred=p,is_correct=ok) for k,p,ok in
           [("s","B",False),("m","BA",True),("f",'[" ０.５ "]',True)]]
    monkeypatch.setattr(api.manager.store,"get_snapshot",lambda _:dict(run=run,items=items))
    path="/api/official/runs/unit-r1/predictions"
    response=client.get(path)
    assert response.status_code==200
    doc=response.json()
    assert official.audit(doc,run["_questions"])["macro_by_type"]==0.666667
    doc["summary"]["valid"]=2
    with pytest.raises(ValueError):
        official.audit(doc,run["_questions"])
    doc=response.json()
    doc["predictions"][0]["id"]="m"
    with pytest.raises(ValueError):
        official.audit(doc,run["_questions"])
    items[0]["is_correct"]=True
    assert client.get(path).status_code==409


def test_all_anomalies_and_denominator():
    q=asdict(Question("0","数学","题",{"A":"甲","B":"乙"},"A","单选题",school_stage="高中"))
    raw=[dict(q,id=str(i)) for i in range(6)]
    items=[dict(question_id="0",pred="A",is_correct=True)]
    for i,err in enumerate(["empty","api_error","invalid_format","invalid_format"],1):
        items.append(dict(question_id=str(i),error_type=err,is_correct=None,
                          parse_rule="parse_error" if i==3 else ""))
    doc=submission.build(dict(run=dict(_questions=raw,total=6,model_id="x",run_id="x"),items=items))
    s=doc["summary"]
    assert s["anomaly_by_reason"]==dict.fromkeys(official.ERRORS,1)
    assert s["attempted"]==5 and s["accuracy"]==1 and s["coverage"]==0.166667
    assert s["macro_by_type"] is None and all(r["score"] is None for r in doc["predictions"][1:])


def test_missing_key_keeps_review():
    class Conn:
        def execute(self,*args):
            return [dict(id="a",subject="数学",question_type="fill_blank",question="填___",
                         choices={},answers=["4"],grade=8,school_stage="初中",
                         canonical_prediction=None,accepted_per_blank=None)]
    q,=bank.load(Conn())
    assert q.review and q.accepted==[["4"]]

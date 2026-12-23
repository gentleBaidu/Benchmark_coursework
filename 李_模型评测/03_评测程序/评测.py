"""独立单模型四轮 评测。默认只验证，--run 才会调用模型。"""
import argparse, zipfile, uuid, os
from collections import Counter
from contextlib import closing
from dataclasses import asdict
import hashlib
import json
import msvcrt
from pathlib import Path
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import webbrowser

import 进度服务 as full
import 分层进阶评测 as exp
import 进阶评测页面 as ui
from 数学填空复核 import review

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(full.PKG))
from backend import evaluator, experiments, model_client, submission
from backend.models import Question

CONFIGS = {p.stem:p for p in (ROOT/"配置").glob("*.json")}
selector = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
selector.add_argument("--model", choices=sorted(CONFIGS), default="granite3.3-8b")
selector.add_argument("--data-root", type=Path, help="包含测试数据和可选历史结果的模型目录")
opts, _ = selector.parse_known_args()
MODEL = exp.read(CONFIGS[opts.model])
if MODEL["id"] != opts.model:
    selector.error("配置文件名和模型ID不一致")
DATA = opts.data_root or ROOT/"本地数据"/opts.model
MID = MODEL["id"]
TAG = MODEL["model_name"]
OUT = ROOT/"新测试结果"/MID
SAMPLE = DATA/"测试数据"/"固定题单.json"
PAPER = DATA/"测试数据"/"全库试卷.zip"
NAMES = ["第一轮 · 全量", "第二轮 · 原序", "第三轮 · 原序", "第四轮 · 选项移位"]
MAX_TOKENS = MODEL["max_tokens"]
PAGE = ui.page().replace("3000 题进阶评测 · 稳定性与抗干扰性",f"{MID} · 四轮评测").replace(
    "追加作答总进度（第 1 轮复用全量结果）","四轮总进度").replace("各模型进度","各轮进度").replace(
    'el("totn").textContent=String(parseInt(el("totn").textContent||"0",10)+1);','')


TEST_FILE=DATA/"测试数据"/"正式测试集10000题ID.txt"
TEST_HASH="2f4ce7adb5cd20223ae5393cfc956346138d31f3c63bda1551b55ce45f35988f"


def test_ids():
    ids=TEST_FILE.read_text(encoding="utf8").splitlines()
    if exp.digest(sorted(ids))!=TEST_HASH or len(set(ids))!=10000:
        raise ValueError("正式测试题号清单校验失败")
    return set(ids)


def plan():
    with zipfile.ZipFile(PAPER) as z:
        raw=json.loads(z.read("paper.json"))["_questions"]
    spec = exp.read(SAMPLE)
    selected = spec["questions"]
    shifts = exp.balanced_shifts(selected)
    paper = [Question(**q) for q in raw]
    lookup = {q.id:q for q in paper}
    if (len(lookup)!=21000 or len(paper)!=21000 or exp.digest(raw)!=spec["paper_id"]
            or spec["paper_id"]!="d8d02c188caaa991fd9f59e3801f2249c71d8a940f7e0061cb3df5ad3fd3fe8a"
            or exp.digest(selected)!="8fe285265c5b261bf23b2ef3bb2704da985b4b8fab2fc1a13c94d401408b6e13"
            or exp.digest(shifts)!=spec["shift_id"] or Counter(shifts.values())!={1:1000,2:1000,3:1000}):
        raise ValueError("全卷或复核版题单校验失败，未开始评测")
    test=test_ids()
    if Counter(q.qtype for q in paper if q.id in test)!={"单选题":9587,"多选题":147,"填空题":266}:
        raise ValueError("正式测试集题型数量不符")
    small = [lookup[r["id"]] for r in selected]
    if any(q.qtype!="单选题" or set(q.options)!=set("ABCD") or q.answer not in q.options for q in small):
        raise ValueError("抽样题中存在无法移位的题目")
    rotated = [experiments.rotate(q,shifts[q.id]) for q in small]
    return [paper,small,small,rotated],selected,shifts


def payload(prompt, kind, blanks):
    system = model_client.SYSTEM_PROMPT if kind=="单选题" else model_client.MIXED_PROMPT
    messages=[dict(role="system",content=system),dict(role="user",content=prompt)]
    ctx=4096
    while ctx < len((system+prompt).encode("utf8"))+MAX_TOKENS+128:
        ctx *= 2
    body=dict(model=TAG,stream=False,truncate=False,messages=messages,keep_alive="5m",
              options=dict(temperature=0,num_ctx=ctx,num_predict=MAX_TOKENS))
    if kind=="填空题":
        body["format"] = dict(type="array",minItems=blanks,maxItems=blanks,
                              items=dict(type="string",minLength=1))
    return body


class Client:
    def __init__(self):
        self.http=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with self.http.open(full.OLLAMA+"/api/tags",timeout=6) as response:
                tags={m["name"].lower():m["digest"] for m in json.load(response)["models"]}
        except OSError:
            import_path=ROOT.parent/"04_本地部署"
            if not (import_path/"activate.py").exists():
                raise RuntimeError("请先启动本机 Ollama 服务")
            sys.path.insert(0,str(import_path))
            import activate
            activate.serve()
            tags={m["name"].lower():m["digest"] for m in activate.api("/api/tags")["models"]}
        if TAG.lower() not in tags:
            raise RuntimeError("本机缺少 "+TAG+"，请先运行 ollama pull "+TAG)
        self.digest=tags[TAG.lower()]
        if MID!="granite3.3-8b":
            self.compat=model_client.OpenAICompatClient(full.OLLAMA+"/v1",TAG,api_key="",
                temperature=0,timeout=300,max_tokens=MAX_TOKENS,extra_body=MODEL.get("extra_body",{}),
                max_retries=0)

    def complete(self,prompt,meta):
        if MID!="granite3.3-8b":
            result=self.compat.complete(prompt,meta)
            self.finish=result.get("finish_reason","")
            self.raw=result.get("text","")
            return result
        body=payload(prompt,meta["qtype"],self.blanks)
        request = urllib.request.Request(full.OLLAMA+"/api/chat", json.dumps(body).encode(),
                                         headers={"Content-Type":"application/json"})
        try:
            with self.http.open(request,timeout=180) as response:
                data=json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.code} "+exc.read(400).decode(errors="replace")) from exc
        if data.get("model")!=TAG or not data.get("done") or not isinstance(data.get("message",{}).get("content"),str):
            raise RuntimeError("本机响应不完整或模型不符")
        self.raw=data["message"]["content"]
        self.finish=data.get("done_reason","")
        text=self.raw.strip()
        return dict(text=text,finish_reason=self.finish,http_status=200,
                    tokens_in=data.get("prompt_eval_count",0),tokens_out=data.get("eval_count",0))


def retryable(row):
    # 输入超过上下文上限时，同一配置重复请求无效，保留请求失败状态。
    msg=row.get("error_msg","").lower()
    return row["error_type"]=="api_error" and not ("http 400" in msg and "longer than the context" in msg)


def ask(client,q):
    client.blanks=len(q.accepted) if q.qtype=="填空题" else 0
    client.finish=""
    client.raw=None
    row=evaluator.evaluate_one(client,q,strict=True,letter_only=True)
    row["finish_reason"]=client.finish
    if client.raw is not None:
        row["raw_output"]=client.raw
    row.pop("reasoning_output",None)
    return row


def signature(papers,selected,shifts):
    files=[evaluator.__file__, model_client.__file__, full.BACKEND/"mixed.py",
           experiments.__file__, exp.__file__, submission.__file__, __file__]
    return dict(test_id_hash=TEST_HASH,tag=TAG,model_id=MID,model_args=MODEL,temperature=0,max_tokens=MAX_TOKENS,
                prompt="Granite原生模板及填空数组约束" if MID=="granite3.3-8b" else "mixed-v1",
                context="4096起按需扩展" if MID=="granite3.3-8b" else "Ollama服务配置",concurrency=1,
                paper=exp.digest([asdict(q) for q in papers[0]]),
                sample=exp.digest(selected),shifts=exp.digest(shifts),
                code={Path(f).name:hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in files})


def save(path,value):
    tmp=path.with_suffix(path.suffix+".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=1),encoding="utf8")
    tmp.replace(path)


def init(db,config):
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY, value TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS answers(r INTEGER, id TEXT, data TEXT, PRIMARY KEY(r,id))")
        db.execute("INSERT OR IGNORE INTO config VALUES(1,?)",(json.dumps(config),))
        if json.loads(db.execute("SELECT value FROM config WHERE id=1").fetchone()[0])!=config:
            raise ValueError("已有断点的权重、脚本或试卷版本不同，拒绝混用")


def load(db,r):
    return {key:json.loads(data) for key,data in db.execute("SELECT id,data FROM answers WHERE r=?",(r,))}


class Board(ui.Board):
    def __init__(self,out,papers,db):
        super().__init__(out,{str(i):name for i,name in enumerate(NAMES,1)},len(papers[1]))
        full.LIVE["split_label"]=f"{MID} · 全量 21000 + 复核版 3000 × 3"
        for i,paper in enumerate(papers,1):
            rows=load(db,i)
            self.grids[str(i)]=["0" if q.id not in rows or retryable(rows[q.id])
                                else ui.code(rows[q.id]) for q in paper]
            self.details[str(i)]="已恢复本机断点"
            if "0" not in self.grids[str(i)]:
                self.status[str(i)]="完成"
        self.push("四轮共 30000 次作答，页面显示原判")

    def open(self,port):
        full.PAGE=PAGE
        url=full.start_progress_server(port,None)
        if not url:
            raise RuntimeError("没有空闲进度端口")
        print("进度页面",url)
        webbrowser.open(url)

    def record(self,r,n,q,row):
        k=str(r)
        now=time.time()
        self.grids[k][n-1]=ui.code(row)
        self.details[k]=f"第 {n} 题 · {q.subject} · {q.qtype}"
        window=self.windows[k]
        window.append(now)
        while len(window)>2 and now-window[0]>60:
            window.popleft()
        full.broadcast(dict(type="item",run=k,id=q.id,c=int(ui.code(row)),q=q.subject,
                            s=" ".join(q.stem.split())[:90],p=row["pred"] or "无效",g=q.answer))
        if now-self.last>=0.8:
            self.push()


def run_round(db,r,paper,client,board):
    rows=load(db,r)
    k=str(r)
    board.active=k
    board.status[k]="进行中"
    board.push(NAMES[r-1]+" · 逐题保存，Ctrl+C 暂停")
    for n,q in enumerate(paper,1):
        if q.id in rows and not retryable(rows[q.id]):
            continue
        for attempt in range(3):
            row=ask(client,q)
            with db:
                db.execute("INSERT OR REPLACE INTO answers VALUES(?,?,?)",
                           (r,q.id,json.dumps(row,ensure_ascii=False)))
            if not retryable(row):
                break
            board.push(f"第 {n} 题请求失败 {attempt+1}/3，已记录")
            if attempt<2:
                time.sleep(2**attempt)
        else:
            raise RuntimeError("连续三次请求失败，重启后从此题续跑。"+row["error_msg"][:200])
        rows[q.id]=row
        board.record(r,n,q,row)
        if n%100==0:
            print(f"第 {r} 轮 {n}/{len(paper)}")
    board.status[k]="完成"
    board.windows[k].clear()
    board.push("导出本轮结果")
    return rows


def export_round(out,r,paper,rows,config,approved=None):
    if (len(rows)!=len(paper) or set(rows)!={q.id for q in paper}
            or any(retryable(x) for x in rows.values())):
        raise ValueError(f"第 {r} 轮未完成，不能作为完整成绩导出")
    raw=[asdict(q) for q in paper]
    name=f"{MID}_{config['batch']}_R{r}"
    run=dict(run_id=name,model_id=MID,model_version=TAG,
             total=len(paper),sample_size=len(paper),_questions=raw,status="succeeded",
             dataset={"split":"all" if r==1 else "stratified_all_3000"},
             subject_code="all",paper_id=exp.digest(raw),protocol_id=exp.digest(config),
             prompt_version="granite-chat-json-v1" if MID=="granite3.3-8b" else "mixed-v1",grading_version="mixed-v1",
             temperature=0,concurrency=1,strict=True,letter_only=True,thinking=False,
             effective_thinking="default-no-control" if MID=="granite3.3-8b" else "disabled",max_tokens=MAX_TOKENS,
             option_order="original" if r!=4 else "balanced_left_rotation")
    def report(records):
        doc=submission.build({"run":run,"items":list(records.values())})
        doc["config"].update(config,round=r)
        return doc
    result=report(rows)
    save(out/f"Predictions_{name}.json",result)
    target=out/f"{name}.items.jsonl"
    tmp=target.with_suffix(".tmp")
    with tmp.open("w",encoding="utf8") as f:
        for q in paper:
            f.write(json.dumps(rows[q.id],ensure_ascii=False)+"\n")
    tmp.replace(target)
    if r==1:
        ids=test_ids()
        subset=[q for q in raw if q["id"] in ids]
        official=dict(run,dataset={"split":"test"},_questions=subset,total=10000,
                      sample_size=10000,paper_id=exp.digest(subset))
        doc=submission.build({"run":official,"items":[rows[q["id"]] for q in subset]})
        doc["config"].update(config,round=1,source_split="all",source_sample_size=21000)
        folder=out/"正式测试集10000题"
        folder.mkdir(exist_ok=True)
        save(folder/f"Predictions_{name}.json",doc)
        exp.csvout(folder/"正式成绩.csv",[dict(维度=key,分组=label,**values)
            for key,buckets in [("总体",{"test":{k:v for k,v in doc["summary"].items() if not isinstance(v,dict)}}),
                                ("题型",doc["summary"]["by_type"]),("学科",doc["summary"]["by_subject"]),
                                ("学段",doc["summary"]["by_stage"])]
            for label,values in buckets.items()])
        details,corrected=review(paper,rows,approved or {})
        extra=report(corrected)
        extra["run_id"]+="_review"
        extra["config"].update(grading_version="mixed-v1+approved",rules=exp.digest(approved or {}))
        extra["review_summary"]=dict(复核规则题数=len(approved or {}),
                                     新增正确=sum(x["复核增加正确"] for x in details),
                                     分类=Counter(x["类别"] for x in details))
        save(out/"填空复核明细.json",details)
        save(out/"第一轮复核版_独立保留.json",extra)
        if details:
            exp.csvout(out/"填空复核索引.csv",[{k:v for k,v in x.items()
                       if k in ("题目ID","学科","类别","原判","复核判定","复核增加正确")} for x in details])
    stats=result["summary"]
    return dict(轮次=NAMES[r-1],应测=stats["expected"],有效=stats["valid"],正确=stats["correct"],
                异常=stats["anomalies"],有效覆盖率=stats["coverage"],得分率=stats["accuracy"],
                题型宏平均=stats["macro_by_type"],截断=sum(x.get("finish_reason")=="length" for x in rows.values()))


def execute(db,out,plan_data,config,client,board,approved):
    papers,selected,shifts=plan_data
    groups,summary=[],[]
    for r,paper in enumerate(papers,1):
        rows=load(db,r) if client is None else run_round(db,r,paper,client,board)
        summary.append(export_round(out,r,paper,rows,config,approved))
        groups.append({q.id:rows[q.id] for q in papers[1]})
        exp.csvout(out/"分轮成绩_原判.csv",summary)
    shared=[q.id for q in papers[1] if all(group[q.id]["is_correct"] is not None for group in groups)]
    exp.csvout(out/"四轮可比成绩.csv",[dict(轮次=i,共同有效数=len(shared),
        本轮缺失或异常=sum(x["is_correct"] is None for x in group.values()),
        可比准确率=sum(group[k]["is_correct"] for k in shared)/len(shared) if shared else "null")
        for i,group in enumerate(groups,1)])
    result=exp.summarize(out,papers[1],groups,selected,shifts)
    exp.csvout(out/"题号与移位.csv",[dict(s,左移位数=shifts[s["id"]]) for s in selected])
    print("四轮导出完成",out)
    print("完全一致率",result["完全一致率"],"选项内容一致率",result["内容一致率"])
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__,parents=[selector],allow_abbrev=False)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--run",action="store_true",help="启动或继续评测")
    mode.add_argument("--verify",action="store_true",help="只检查题库")
    mode.add_argument("--export",action="store_true",help="离线重新导出已完成的轮次")
    parser.add_argument("--port",type=int,default=8768)
    parser.add_argument("--no-browser",action="store_true")
    parser.add_argument("--rules",type=Path,help="仅限离线导出，按题目 ID 指定额外允许的整组填空答案")
    args=parser.parse_args()
    if args.rules and not args.export:
        parser.error("--rules 仅用于 --export")
    if args.run and not any(s == "--model" or s.startswith("--model=") for s in sys.argv[1:]):
        parser.error("请选择模型")
    if not all(p.is_file() for p in (PAPER,SAMPLE,TEST_FILE)):
        parser.error(f"缺少授权试卷或题单，请用 --data-root 指定包含测试数据的目录。当前目录 {DATA}")
    data=plan()
    config=signature(*data)
    print("试卷校验通过",Counter(q.qtype for q in data[0][0]))
    print("正式测试集 10000 题，随第一轮自动导出")
    print("四轮题量",[len(p) for p in data[0]],"移位",Counter(data[2].values()))
    dbfile=OUT/"断点.sqlite"
    if not (args.run or args.export):
        historical=list((DATA/"历史结果").rglob("Predictions*.json"))
        if not historical:
            print(MID, TAG, "题单检查完成，无历史答卷，跳过历史检查。未调用模型。")
            return
        if len(historical)!=5:raise ValueError("历史记录应包含全库、正式测试和三轮补测共5份答卷")
        for item in historical:
            doc=exp.read(item)
            expected=test_ids() if doc["split"]=="test" else {q.id for q in data[0][doc["config"]["round"]-1]}
            if doc["model_id"]!=MID or len(doc["predictions"])!=len(expected) or {x["id"] for x in doc["predictions"]}!=expected:
                raise ValueError("历史答卷与模型或题单不符")
        print(MID,TAG)
        print("未调用模型。历史答卷核对通过。")
        return
    if args.export and not dbfile.exists():
        raise ValueError("本机还没有该批次的作答")
    OUT.mkdir(exist_ok=True,parents=True)
    with (OUT/"实验.lock").open("a+b") as guard,closing(sqlite3.connect(dbfile)) as db:
        try:
            msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            raise RuntimeError("已有实例在运行，请查看已有进度页") from None
        prior=db.execute("SELECT value FROM config WHERE id=1").fetchone() if db.execute("SELECT 1 FROM sqlite_master WHERE name='config'").fetchone() else None
        old=json.loads(prior[0]) if prior else {}
        client=None
        if args.run and (not prior or db.execute("SELECT count(*) FROM answers").fetchone()[0]<30000 or db.execute("SELECT 1 FROM answers WHERE json_extract(data,'$.error_type')='api_error' LIMIT 1").fetchone()):
            client=Client()
        config["batch"]=old.get("batch") or uuid.uuid4().hex[:12]
        config["digest"]=client.digest if client else old.get("digest")
        init(db,config)
        save(OUT/"配置.json",config)
        if args.export:
            rules=exp.read(args.rules) if args.rules else {}
            if not isinstance(rules,dict):
                raise ValueError("规则应为题号到整组答案列表的 JSON 对象")
            dest=OUT/"离线复核"/exp.digest(rules)[:16]
            dest.mkdir(exist_ok=True,parents=True)
            save(dest/"规则.json",rules)
            for r,paper in enumerate(data[0],1):
                rows=load(db,r)
                if len(rows)<len(paper) or any(retryable(row) for row in rows.values()):
                    print(f"第 {r} 轮尚未完成，只导出之前完整的轮次。")
                    break
                export_round(dest,r,paper,rows,config,rules)
            print("离线复核目录",dest)
            return
        board=Board(OUT,data[0],db)
        if not args.no_browser:
            board.open(args.port)
        full.keep_awake()
        try:
            execute(db,OUT,data,config,client,board,{})
        except (Exception,KeyboardInterrupt) as exc:
            if board.active:
                board.status[board.active]="暂停"
            board.push("已暂停，断点已保留。"+str(exc)[:120],finished=True)
            time.sleep(0.5)
            raise
        board.push("全部完成。请查看分轮成绩、进阶指标和填空复核明细。",finished=True)
        if not args.no_browser and sys.stdin.isatty():
            input("按回车关闭进度页服务。")


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("已暂停，使用相同参数续测。")
    except (OSError,ValueError,RuntimeError,sqlite3.Error) as exc:
        sys.exit(str(exc))

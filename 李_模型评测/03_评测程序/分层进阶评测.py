"""从全库冻结试卷按学科、学段、年级分层抽样。默认只生成题单。"""
from collections import defaultdict, Counter
from pathlib import Path
import argparse, csv, json, re, sqlite3, sys, hashlib
import 进度服务 as full

ROOT = Path(__file__).resolve().parent
FIELDS = ("subject","school_stage","grade")


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                     separators=(",",":")).encode()).hexdigest()


def allocate(cap, n, minimum=None):
    """先覆盖各非空层，再给当前最少的层补配额，不超过实际容量。"""
    taken = dict(minimum or {k:1 for k in cap})
    if not sum(taken.values()) <= n <= sum(cap.values()):
        raise ValueError("配额超出可覆盖范围")
    for _ in range(n-sum(taken.values())):
        k = min((k for k in cap if taken[k]<cap[k]), key=lambda k:(taken[k],k))
        taken[k] += 1
    return taken


def sample(paper, seed=42, total=4000):
    pools = defaultdict(list)
    for q in paper:
        opts = q["options"]
        if q["qtype"]!="单选题" or set(opts)!=set("ABCD") or q.get("images"):continue
        texts = {str(v).strip() for v in opts.values()}
        if len(texts)!=4 or "" in texts:continue
        # 排除常见的按位置引用其他选项的表述。
        if any(re.search(r"以上(选项|答案|说法|各项)?(都|均|全)|上述(选项|各项)|[A-D]、[A-D]两项|all of the above|none of the above",v,re.I) for v in texts):continue
        pools[q["subject"], q["school_stage"], str(q["grade"] or "未标注")].append(q["id"])
    counts = Counter()
    floors = Counter()
    for (s,t,g),ids in pools.items():
        counts[s,t]+=len(ids)
        floors[s,t]+=1
    subjects = sorted({k[0] for k in counts})
    stages = ("初中","高中")
    quotas = allocate({s:sum(counts[s,t] for t in stages) for s in subjects},total)
    low = {s:max(floors[s,"初中"],quotas[s]-counts[s,"高中"]) for s in subjects}
    high = {s:min(counts[s,"初中"],quotas[s]-floors[s,"高中"]) for s in subjects}
    junior = allocate(high,total//2,low)
    selected, report = [], []
    for s in subjects:
        for t,n in zip(stages,(junior[s],quotas[s]-junior[s])):
            if not n:continue
            cap = {g:len(v) for (a,b,g),v in pools.items() if (a,b)==(s,t)}
            plan = allocate(cap,n)
            for g in sorted(plan):
                ids = sorted(pools[s,t,g],key=lambda i:digest([seed,i]))
                selected.extend(dict(id=i,subject=s,school_stage=t,grade=g) for i in ids[:plan[g]])
                report.append(dict(学科=s,学段=t,年级=g,候选数=len(ids),抽取数=plan[g]))
    selected.sort(key=lambda r:digest([seed,"order",r["id"]]))
    assert len(selected)==len({r["id"] for r in selected})==total
    assert len(report)==len(pools) and all(r["抽取数"]>0 for r in report)
    assert Counter(r["school_stage"] for r in selected)=={"初中":total//2,"高中":total-total//2}
    return selected,report


def csvout(path, rows):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def read(p):
    return json.loads(p.read_bytes())


def balanced_shifts(selected):
    """在每个学科、学段、年级组合内轮流分配三种移位，跨层接续。"""
    order = sorted(selected, key=lambda r: tuple(r[f] for f in FIELDS))
    return {r["id"]: i % 3 + 1 for i, r in enumerate(order)}


def summarize(out,paper,rows,selected,shifts=None):
    from backend import experiments
    groups=defaultdict(list)
    for q,r in zip(paper,selected):
        groups["总体","全部"].append(q)
        for field in FIELDS:groups[field,r[field]].append(q)
        groups["分层","/".join(r[f] for f in FIELDS)].append(q)
    reports=[]
    for (dim,name),qs in groups.items():
        end = 3 if shifts else 5
        stable=experiments.analyze(qs,rows[:end],False,1,0)
        robust=experiments.analyze(qs,[rows[0],*rows[end:]],True,1,0,shifts=shifts)
        reports.append(dict(维度=dim,组别=name,题数=len(qs),完全一致率=stable["unanimous_rate"],
            平均一致率=stable["mean_agreement"],稳定正确率=stable["stable_correct_rate"],
            稳定错误率=stable["stable_wrong_rate"],重复有效率=stable["valid_response_rate"],
            抗干扰有效率=robust["valid_response_rate"],内容一致率=robust["content_consistency"],
            有效配对一致率=robust["valid_content_consistency"],抗干扰正确率=robust["robust_accuracy"],
            原序正确率=robust["paired_baseline_accuracy"],移位正确率=robust["rotated_accuracy"],
            正确率下降=robust["accuracy_drop"],有效配对下降=robust["valid_accuracy_drop"]))
    csvout(out/"进阶指标.csv",reports)
    print(out/"进阶指标.csv")
    return reports[0]



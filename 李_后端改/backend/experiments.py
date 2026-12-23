"""冻结试卷上的重复作答和循环移位实验。第 0 轮为已有任务。"""
from collections import Counter, defaultdict
from dataclasses import asdict, replace
import random
import secrets
import threading

from backend import stats
from backend.models import Question
from backend.runner import RunBusy, fingerprint, now


def mapping(options, shift):
    labels = sorted(options)
    return dict(zip(labels, labels[shift:] + labels[:shift]))


def rotate(q, shift):
    labels = mapping(q.options, shift)
    return replace(q, options={k: q.options[v] for k, v in labels.items()},
                   answer=next(k for k, v in labels.items() if v == q.answer))


def complete(snapshot):
    run, items = snapshot["run"], snapshot["items"]
    paper = run.get("_questions", [])
    ids = {q["id"] for q in paper}
    if (run["status"] != "succeeded" or not ids or len(paper) != len(ids)
            or len(ids) != run["total"] or len(items) != len(ids)
            or ids != {r["question_id"] for r in items}
            or fingerprint(paper) != run.get("paper_id")):
        raise ValueError("需要成功完成、题号完整且快照未变的任务")


def start(manager, source_id, kind, rounds, sample_size, seed):
    snapshot = manager.store.get_snapshot(source_id)
    if not snapshot:
        raise LookupError("原任务不存在")
    complete(snapshot)
    source = snapshot["run"]
    if source.get("option_order") != "original" or source.get("experiment"):
        raise ValueError("请使用原始选项顺序的基础任务")
    template, job = manager.prepare(
        source["model_id"], source["subject_code"], None, replay_run_id=source_id,
        temperature=source.get("temperature"), thinking=source.get("thinking"),
        concurrency=source["concurrency"], strict=source["strict"], benchmark=source["benchmark"])
    for key in ("protocol_id", "paper_id", "_model_endpoint_id", "max_tokens",
                "model_parameters", "concurrency", "letter_only"):
        if template.get(key) != source.get(key):
            raise ValueError("模型或评测配置已改变，请重新建立基线：" + key)
    questions = job["questions"]
    perturb = kind == "robustness"
    if perturb:
        # 位置统计的定义针对唯一正确选项，保留原口径。
        questions = [q for q in questions if q.qtype not in ("多选题", "填空题")]
        if not questions:
            raise ValueError("选项移位抗干扰实验需要单选题")
    if sample_size:
        if sample_size > len(questions):
            raise ValueError("抽样数超过基线题量")
        if sample_size < len(questions):
            questions = sorted(random.Random(seed).sample(questions, sample_size), key=lambda q: q.id)
    if any(not q.is_answerable for q in questions):
        raise ValueError("题目缺少有效选项或标准答案")
    rounds = rounds or (4 if perturb else 5)
    if perturb:
        rounds = min(rounds, max(len(q.options) for q in questions))
    ids = [source_id] + ["r_" + secrets.token_hex(16) for _ in range(rounds - 1)]
    group = dict(kind=kind, run_ids=ids, sample_seed=seed, sample_size=len(questions))
    if rounds - 1 > manager.max_queue:
        raise RunBusy("轮数超过队列容量")
    jobs = []
    for i, rid in enumerate(ids[1:], 1):
        # 每题最多轮换一整圈，不重复原始排列。
        picked = [rotate(q, i) for q in questions if len(q.options) > i] if perturb else questions
        paper = [asdict(q) for q in picked]
        dataset = dict(template.get("dataset") or {}, selected=len(picked), mode="experiment")
        run = dict(template, run_id=rid, created_at=now(), dataset=dataset,
                   experiment=dict(group, index=i), total=len(picked), sample_size=len(picked),
                   _questions=paper, _question_ids=[q.id for q in picked], paper_id=fingerprint(paper))
        if perturb:
            run["option_order"] = f"rotation_{i}"
            run["protocol_id"] = fingerprint([template["protocol_id"], run["option_order"]])
        jobs.append((run, dict(job, run_id=rid, questions=picked, cancel=threading.Event())))
    created = manager.enqueue_group(jobs)
    return {**group, "runs": created, "additional_calls": sum(r["total"] for r in created)}


def rate(a, b):
    return round(a / b, 4) if b else None


def analyze(paper, rows, perturb, page, size, *, shifts=None):
    """按原题号及选项身份配对。无效、缺失回答不计入任何一致票。"""
    if shifts is not None and (not perturb or len(rows) != 2):
        raise ValueError("逐题指定移位仅适用于原序与一次扰动的配对实验")
    details, positions = [], defaultdict(Counter)
    same = stable_correct = stable_wrong = valid = attempts = 0
    modal_sum = 0
    pairs = before = after = matched = lost = gained = 0
    valid_pairs = valid_lost = valid_gained = 0
    for idx, q in enumerate(paper):
        answers, letters = [], []
        for i, row in enumerate(rows):
            if perturb and i >= len(q.options):
                break
            r = row[q.id]
            offset = i if perturb else 0
            if i and shifts is not None:
                offset = shifts[q.id]
                if not 0 < offset < len(q.options):
                    raise ValueError("无效移位量")
            keys = mapping(q.options, offset)
            pred = r.get("pred") if r.get("is_correct") is not None and not r.get("error_type") else None
            original = keys.get(pred) if perturb else pred
            if q.qtype == "填空题" and r.get("is_correct") is True:
                original = q.answer
            letters.append(pred)
            answers.append(original)
            attempts += 1
            valid += original is not None
            if perturb:
                gold = next(k for k, v in keys.items() if v == q.answer)
                positions[len(keys), gold]["gold"] += 1
                if original:
                    positions[len(keys), pred]["chosen"] += 1
                    positions[len(keys), gold]["correct"] += original == q.answer
                if i:
                    a, b = answers[0] == q.answer, original == q.answer
                    pairs += 1
                    before += a
                    after += b
                    lost += a and not b
                    gained += b and not a
                    if answers[0] and original:
                        valid_pairs += 1
                        matched += answers[0] == original
                        valid_lost += a and not b
                        valid_gained += b and not a
        votes = Counter(a for a in answers if a is not None)
        most = max(votes.values(), default=0)
        unanimous = most == len(answers)
        same += unanimous
        stable_correct += unanimous and answers[0] == q.answer
        stable_wrong += unanimous and answers[0] != q.answer
        modal_sum += most / len(answers)
        if (page - 1) * size <= idx < page * size:
            details.append(dict(question_id=q.id, gold=q.answer, displayed=letters,
                                original=answers, labels=sorted(q.options), agreement=rate(most, len(answers)), unanimous=unanimous))
    n = len(paper)
    result = dict(total=n, attempts=attempts, valid_response_rate=rate(valid, attempts),
                  unanimous_rate=rate(same, n), mean_agreement=rate(modal_sum, n),
                  stable_correct_rate=rate(stable_correct, n), stable_wrong_rate=rate(stable_wrong, n),
                  page=page, size=size, items=details)
    if perturb:
        result.update(pairs=pairs, valid_pairs=valid_pairs, paired_baseline_accuracy=rate(before, pairs),
                      rotated_accuracy=rate(after, pairs), accuracy_drop=rate(before-after, pairs),
                      content_consistency=rate(matched, pairs), valid_content_consistency=rate(matched, valid_pairs),
                      correct_to_incorrect_or_invalid=lost, incorrect_or_invalid_to_correct=gained,
                      valid_accuracy_drop=rate(valid_lost-valid_gained, valid_pairs),
                      robust_accuracy=rate(stable_correct, n))
        result["positions"] = []
        for (count, label), v in sorted(positions.items()):
            denom = sum(c["chosen"] for (k, _), c in positions.items() if k == count)
            result["positions"].append(dict(option_count=count, label=label, chosen=v["chosen"],
                                            chosen_rate=rate(v["chosen"], denom), gold=v["gold"],
                                            accuracy=rate(v["correct"], v["gold"])))
    return result


def report(store, run_id, page, size):
    member = store.get_summary(run_id)
    if not member:
        raise LookupError("实验任务不存在")
    group = member.get("experiment")
    if not group:
        raise ValueError("请传入实验子任务 ID")
    ids = group["run_ids"]
    states = [store.get_summary(rid) for rid in ids]
    if not all(states):
        raise LookupError("实验轮次已删除")
    result = dict(kind=group["kind"], run_ids=ids, statuses=[s["status"] for s in states],
                  model_id=member["model_id"], sample_seed=group["sample_seed"])
    if any(s["status"] != "succeeded" for s in states):
        return dict(result, ready=False)
    perturb = group["kind"] == "robustness"
    rows, scores = [], []
    for i, rid in enumerate(ids):
        snapshot = store.get_snapshot(rid)
        if not snapshot:
            raise LookupError("实验轮次已删除")
        complete(snapshot)
        run = snapshot["run"]
        if i == 0:
            base = run
            candidates = [q for q in base["_questions"] if not perturb or
                          q.get("qtype") not in ("多选题", "填空题")]
            if group["sample_size"] < len(candidates):
                candidates = sorted(random.Random(group["sample_seed"]).sample(
                    candidates, group["sample_size"]), key=lambda q: q["id"])
            chosen = {q["id"] for q in candidates}
            paper = [Question(**q) for q in candidates]
            if len(paper) != group["sample_size"]:
                raise ValueError("实验题号不匹配")
        else:
            expected = [asdict(rotate(q, i) if perturb else q) for q in paper
                        if not perturb or len(q.options) > i]
            expected_protocol = fingerprint([base["protocol_id"], f"rotation_{i}"]) if perturb else base["protocol_id"]
            if (run["protocol_id"] != expected_protocol or run["paper_id"] != fingerprint(expected) or run.get("experiment") != dict(group, index=i)
                    or run.get("_model_endpoint_id") != base.get("_model_endpoint_id")):
                raise ValueError("实验试卷或模型不匹配")
        items = [r for r in snapshot["items"] if r["question_id"] in chosen]
        rows.append({r["question_id"]: {k: r.get(k) for k in ("pred", "is_correct", "error_type")}
                     for r in items})
        score = stats.overall(items)
        scores.append({k: score[k] for k in ("total", "correct", "accuracy", "valid_accuracy",
                                              "valid_response_rate", "ci95", "invalid", "api_error")})
    return dict(result, ready=True, has_api_errors=any(s["api_error"] for s in scores),
                rounds=scores, **analyze(paper, rows, perturb, page, size))

"""冻结试卷上的重复作答和循环移位实验。第 0 轮为已有任务。"""
from collections import Counter, defaultdict
from dataclasses import asdict, replace
import random
import secrets
import threading


from backend.models import Question



def mapping(options, shift):
    labels = sorted(options)
    return dict(zip(labels, labels[shift:] + labels[:shift]))


def rotate(q, shift):
    labels = mapping(q.options, shift)
    return replace(q, options={k: q.options[v] for k, v in labels.items()},
                   answer=next(k for k, v in labels.items() if v == q.answer))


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



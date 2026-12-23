"""多选与填空的统一解析。预测保留原顺序空位，评分仅使用题库公布的等价答案。"""
import json
import re
import unicodedata


def normalize(value):
    # 仅转换全半角，不把数学上标、下标归并为普通数字。
    return "".join(unicodedata.normalize("NFKC", c)
                   if unicodedata.east_asian_width(c) in ("F", "H") else c
                   for c in value.strip())


def parse(q, raw, strict=False):
    body = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I).strip()
    if not body or "<think>" in body.lower():
        return "", "empty", ""
    if not strict:
        body = re.sub(r"^(?:答案|answer)\s*[:：]\s*", "", body, flags=re.I)
    multi = q.qtype == "多选题"
    if body.startswith("["):
        try:
            parts = json.loads(body)
        except ValueError:
            return "", "invalid_format", "parse_error"
    elif multi:
        parts = list(re.sub(r"[\s,，、;；]", "", body.upper()))
    elif not strict:
        parts = re.split("[;；]", body) if len(q.accepted) > 1 else [body]
    else:
        return "", "invalid_format", ""
    if not isinstance(parts, list) or not parts or not all(isinstance(x, str) and x.strip() for x in parts):
        return "", "invalid_format", ""
    if multi:
        selected = {x.strip().upper() for x in parts}
        if not selected <= q.options.keys():
            return "", "invalid_format", ""
        return "".join(sorted(selected)), "", "multiple_choice"
    if len(parts) != len(q.accepted):
        return "", "invalid_format", ""
    values = [normalize(x) for x in parts]
    return json.dumps(values, ensure_ascii=False), "", "fill_blank"


def matches(q, pred):
    if not pred:
        return None
    if q.qtype != "填空题":
        return pred == q.answer
    values = json.loads(pred)
    return len(values) == len(q.accepted) and all(
        normalize(value) in {normalize(a) for a in allowed}
        for value, allowed in zip(values, q.accepted))


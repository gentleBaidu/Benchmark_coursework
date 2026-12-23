"""独立复核层。只建议复核，不把数学启发式判断写回原判。"""
import json
import re
from fractions import Fraction


def notation(text):
    from backend.mixed import normalize
    s = normalize(text).strip().strip("$").strip().rstrip("。．")
    s = re.sub(r"\\(?:left|right)(?![a-zA-Z])", "", s)
    for a, b in [(r"\times","×"),(r"\cdot","×"),(r"\pi","π"),("−","-"),
                 ("–","-"),("﹣","-"),(">=","≥"),("<=","≤"),("!=","≠")]:
        s = s.replace(a, b)
    for token, symbol in [(r"ge(?:qslant|q)?","≥"),(r"le(?:qslant|q)?","≤"),("neq?","≠")]:
        s = re.sub(r"\\(?:"+token+r")(?![a-zA-Z])",symbol,s)
    s = re.sub(r"\\(?:d|t)?frac\s*\{\s*(-?\d+)\s*\}\s*\{\s*(\d+)\s*\}",r"\1/\2",s)
    s = re.sub(r"(?:\\sqrt|√)\s*[\{\(]\s*(\d+)\s*[\}\)]",r"√\1",s)
    s = re.sub(r"\^\s*\{\s*(-?\d+)\s*\}",r"^\1",s)
    s = re.sub("[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+",lambda m:"^"+m[0].translate(
        str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻","0123456789-")),s)
    s = re.sub(r"[\s\u200b]+","",s)
    s = re.sub(r"\(\{([^{}]+)\}\)",r"(\1)",s)
    return s


def number(s):
    if len(s)>80:
        return None
    s = re.sub(r"^\((-?\d+)\)/\((\d+)\)$",r"\1/\2",s)
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)(?:×10\^|[eE])([+-]?\d{1,2})",s)
    if match:
        return Fraction(match[1])*Fraction(10)**int(match[2])
    if re.fullmatch(r"-?\d+(?:\.\d+|/\d+)?",s):
        try:
            return Fraction(s)
        except ZeroDivisionError:
            pass
    return None


def factors(s):
    # 仅识别简单单项式前缀和完整的括号因式，禁止执行模型输出。
    s = re.sub(r"(?<=[\da-zA-Z)])(?:×|\*)(?=\()","",s)
    parts = re.findall(r"\([a-zA-Z0-9+^-]+\)(?:\^\d+)?",s)
    prefix = re.match(r"-?\d*[a-zA-Z]*",s)[0]
    if parts and prefix+"".join(parts)==s:
        return prefix, sorted(parts)
    return None


def classify(q, item):
    from backend.mixed import normalize
    if item["error_type"]:
        if item.get("finish_reason")=="length":
            return "输出截断"
        return "异常："+item["error_type"]
    if item["is_correct"] is True:
        return "原判正确"
    if q.subject != "数学":
        return "其他学科待查"
    values = json.loads(item["pred"])
    if len(values)!=len(q.accepted):
        return "空位数量不符"
    if re.search(r"答案不唯一|写出一个|任写|写一个|只填一个|可以是|可以为|一个可能",q.stem+str(q.accepted)):
        return "多解或附注待核"
    if re.search(r"最简|保留|精确|取整|用.{0,4}分数|单位|科学记数法|分解因式|因式分解",q.stem):
        constrained=True
    else:
        constrained=False
    reasons=[]
    for v,allowed in zip(values,q.accepted):
        if normalize(v) in {normalize(x) for x in allowed}:
            continue
        s = notation(v)
        refs=[notation(x) for x in allowed]
        if s and s in refs:
            reasons.append("书写差异")
        elif number(s) is not None and any(number(s)==number(x) for x in refs):
            reasons.append("数值等价")
        elif factors(s) and any(factors(s)==factors(x) for x in refs):
            reasons.append("因式等价")
        else:
            return "其余错答待查"
    return "、".join(dict.fromkeys(reasons))+("（核对题目限制）" if constrained else "")


def review(paper, items, approved):
    """每个允许项是一整组有序空位，避免多空交叉拼接。"""
    from backend.mixed import normalize
    fills = {q.id:q for q in paper if q.qtype=="填空题"}
    for key, alternatives in approved.items():
        if key not in fills or not isinstance(alternatives,list) or not alternatives:
            raise ValueError("复核规则题号或答案表错误 "+key)
        for row in alternatives:
            if (not isinstance(row,list) or len(row)!=len(fills[key].accepted)
                    or not all(isinstance(a,str) and a.strip() for a in row)):
                raise ValueError("复核规则空位错误 "+key)
    details, corrected = [], dict(items)
    for key,q in fills.items():
        item = items[key]
        reason = classify(q,item)
        updated = False
        if item["is_correct"] is False and key in approved:
            values = list(map(normalize,json.loads(item["pred"])))
            updated = any(values==list(map(normalize,row)) for row in approved[key])
            if updated:
                corrected[key]=dict(item,is_correct=True)
        details.append(dict(题目ID=key,学科=q.subject,题干=q.stem,允许答案=q.accepted,
                            原始回答=item["raw_output"],解析答案=item["pred"],原判=item["is_correct"],
                            类别=reason,复核增加正确=updated,复核判定=corrected[key]["is_correct"]))
    return details,corrected

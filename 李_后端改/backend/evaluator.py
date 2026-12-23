# -*- coding: utf-8 -*-
"""评测引擎：组 prompt → 调模型 → 解析答案 → 判分。与数据库、具体模型无关。

判分版本说明：
- single-choice-v2：宽松模式只接受"前缀 + 字母 (+ 逗号/句号 + 因为/理由/解析)"的精确格式，
  "答案是B"、"【答案】B"、"**B**"、"答案：B\\n解析：…" 等常见回答被判为 invalid_format。
- single-choice-v3：先做规范化（NFKC、去 <think>、去 Markdown 标记、只看首个非空行），
  再按"扩展前缀 + 字母 + 允许的尾注"分级解析；严格模式仍只接受纯字母。
"""
from backend import mixed
from backend.model_client import MockClient
import re
import time
import unicodedata
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

PROMPT_VERSION = "v1"
GRADING_VERSION = "single-choice-v3"
TRUNCATED_OUTPUT = "模型输出达到长度上限"

_THINK = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
# 答题前缀：【答案】/ 答案：/ 答案是 / 正确答案 / 最终答案 / 我选 / 选 / Answer:
_PREFIX = re.compile(
    r"(?:正确答案|最终答案|参考答案|答案|选项|我选|选|answer)"
    r"\s*(?:是|为)?\s*[:：]?\s*",
    re.IGNORECASE | re.ASCII,
)
_LETTER = re.compile(r"^([A-Z])", re.IGNORECASE | re.ASCII)
# 字母后面允许出现的内容：空白 / 一个括号注释 / 一个标点 / 以"因为/理由/解析/解释"开头的说明
_TAIL = re.compile(
    r"^(?:\s*(?:[（(][^（）()]*[）)])?\s*(?:[.。、，,;；:：]\s*(?:(?:因为|理由|解析|解释).*)?)?)?\s*$",
    re.ASCII | re.DOTALL,
)
_LETTER_TEXT = re.compile(r"^([A-Z])\s*[.。、:：]\s*(.+)$", re.IGNORECASE | re.ASCII)
_STRICT_FORM = re.compile(r"^\s*[（(]?([A-Z])[）)]?\s*[.。]?\s*$", re.IGNORECASE | re.ASCII)


def normalize_output(text: str) -> str:
    """规范化模型输出：去思考段、去 Markdown 标记，只保留首个非空行。"""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text or "")
    if "<think>" in text.lower():
        if "</think>" not in text.lower():
            return ""            # 思考没结束就被截断，没有最终答案
        text = _THINK.sub("", text)
    for line in text.splitlines():
        line = line.replace("*", "").replace("`", "").replace("【", "").replace("】", "")
        line = line.replace("[", "").replace("]", "").strip()
        if line:
            return line
    return ""


def parse_answer_detail(text: str, strict: bool = False, letter_only: bool = False):
    """返回 (字母, 错误类型, 命中规则)。规则 ∈ {"", "strict", "bare", "labeled"}。

    宽松：接受明确的答题前缀、Markdown 标记和解释性尾注。
    严格：只接受单字母及其常见排版。
    两种模式都拒绝：多字母（A或B）、否定式回答（A 不正确）、带犹豫的句子。
    """
    if not text or not text.strip():
        return "", "empty", ""
    if letter_only:
        option = text.strip()
        return (option, "", "strict") if re.fullmatch(r"[A-Z]", option) else ("", "invalid_format", "")
    line = normalize_output(text)
    if not line:
        return "", "empty", ""
    if strict:
        match = _STRICT_FORM.fullmatch(line)
        return (match.group(1).upper(), "", "strict") if match else ("", "invalid_format", "")
    body, rule = line, "bare"
    # 以最后一个答题前缀为界，只看其后的内容（"A不对，答案是B" → B）
    prefixes = [m for m in _PREFIX.finditer(line) if m.end() < len(line)]
    if prefixes:
        body, rule = line[prefixes[-1].end():], "labeled"
    letter = _LETTER.match(body)
    if not letter or not _TAIL.match(body[1:]):
        return "", "invalid_format", ""
    return letter.group(1).upper(), "", rule


def _letter_text_fallback(text: str, options: dict):
    line = normalize_output(text)
    if not line:
        return None
    match = _LETTER_TEXT.fullmatch(line)
    if not match:
        return None
    letter = match.group(1).upper()
    rest = match.group(2).strip()
    if rest and options.get(letter) and rest == str(options[letter]).strip():
        return letter
    return None


def parse_answer(text: str, strict: bool = False):
    """返回 (字母, 错误类型)，兼容旧调用方式。"""
    pred, err, _ = parse_answer_detail(text, strict=strict)
    return pred, err


def build_prompt(q) -> str:
    """按题目实际选项生成 prompt（库里选项数 2~26 个，不能写死 A-D）。"""
    if q.qtype == "填空题":
        return (f"题目：{q.stem}\n请按空位顺序只输出含 {len(q.accepted)} 个字符串的 JSON 数组，"
                "数学表达式中的反斜杠须按 JSON 转义，不要解释。")
    opts = "\n".join(f"{k}. {q.options[k]}" for k in sorted(q.options))
    if q.qtype == "多选题":
        return f"题目：{q.stem}\n\n{opts}\n\n多选题，只输出所有正确选项的字母，例如 AC，不要解释。"
    return (f"题目：{q.stem}\n\n{opts}\n\n"
            f"请只回答正确选项的字母，不要解释。")


def evaluate_one(client, q, strict: bool = False, letter_only: bool = False) -> dict:
    prompt = build_prompt(q)
    t0 = time.perf_counter()
    raw, err_type, err_msg = "", "", ""
    tokens_in = tokens_out = 0
    http_status = None
    reasoning, parse_rule = "", ""
    try:
        meta = {"id": q.id, "labels": sorted(q.options), "qtype": q.qtype}
        if isinstance(client, MockClient):
            meta.update(answer=q.answer, strict=strict or letter_only)
        out = client.complete(prompt, meta=meta)
        http_status = out.get("http_status")
        raw = (out.get("text") or "").strip()
        reasoning = (out.get("reasoning") or "").strip()
        tokens_in = out.get("tokens_in", 0)
        tokens_out = out.get("tokens_out", 0)
        if out.get("finish_reason") in ("length", "max_tokens"):
            # 思考没写完就被截断：不算模型答错，单独记为 truncated
            pred, err_type, err_msg = "", "invalid_format" if raw else "empty", TRUNCATED_OUTPUT
        elif q.qtype in ("多选题", "填空题"):
            pred, err_type, parse_rule = mixed.parse(q, raw, strict)
        else:
            pred, parse_err, parse_rule = parse_answer_detail(raw, strict=strict, letter_only=letter_only)
            if parse_err == "invalid_format" and not strict:
                # "B. 北京"：字母后原样重复了选项文本，视为明确作答
                pred = _letter_text_fallback(raw, q.options) or ""
                parse_err, parse_rule = "" if pred else parse_err, "letter_text" if pred else ""
            if parse_err:
                err_type = parse_err
            elif pred not in q.options:
                pred, err_type = "", "invalid_format"
    except Exception as e:  # 接口异常计入 api_error，不中断整批
        http_status = getattr(e, "http_status", http_status)
        pred, err_type, err_msg = "", "api_error", str(e)[:200]
    latency_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "question_id": q.id,
        "http_status": http_status,
        "subject": q.subject,
        "qtype": q.qtype,
        "difficulty": q.difficulty,
        "knowledge": q.knowledge,
        "stem": q.stem,
        "options": q.options,
        "images": q.images,
        "gold": q.answer,
        "pred": pred,
        "is_correct": mixed.matches(q, pred),
        "error_type": err_type,
        "error_msg": err_msg,
        "parse_rule": parse_rule,
        "raw_output": raw,
        "reasoning_output": reasoning,
        "prompt": prompt,
        "latency_ms": latency_ms,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
    }


def run_eval(client, questions, concurrency: int = 1, progress=None,
             should_stop=None, strict: bool = False, letter_only: bool = False) -> list:
    """并发跑完所有题；progress(done, total, result) 报进度，should_stop() 支持取消。

    并发 > 1 时维持"在飞数 = concurrency"的滑动窗口：完成一题就回调一题，
    不再按批等待（旧实现同批里最慢的一题会拖住其他已完成题的落盘）。
    返回顺序为完成顺序，取消时未发出的题目不会执行。
    """
    def stopped():
        return bool(should_stop and should_stop())

    def report(results, total, r):
        results.append(r)
        if progress:
            progress(len(results), total, r)

    results = []
    total = len(questions)
    if concurrency <= 1:
        for q in questions:
            if stopped():
                break
            report(results, total, evaluate_one(client, q, strict=strict, letter_only=letter_only))
        return results

    pool = ThreadPoolExecutor(max_workers=concurrency)
    try:
        pending, queue = set(), iter(questions)

        def fill():
            """仅在任务继续执行时提交新题。"""
            while len(pending) < concurrency and not stopped():
                try:
                    q = next(queue)
                except StopIteration:
                    break
                pending.add(pool.submit(evaluate_one, client, q, strict=strict, letter_only=letter_only))

        fill()
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                report(results, total, future.result())
            fill()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return results

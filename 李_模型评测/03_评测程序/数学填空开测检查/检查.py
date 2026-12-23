"""离线检查当前评测包的数学填空判分，另可整理已落盘的待复核项。"""
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def save(label, data):
    file = ROOT / (label + "_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".json")
    with file.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("本地报告", file)


def preflight(folder):
    if folder.is_file():
        folder = folder.parent
    if (folder / "backend" / "mixed.py").is_file():
        folder = folder / "backend"
    if folder.name != "backend" or not (folder / "mixed.py").is_file():
        raise ValueError("请指定本次实际运行的 backend 文件夹（内含 mixed.py）。")
    sys.path.insert(0, str(folder.parent))
    from backend import evaluator, mixed
    from backend.models import Question
    if Path(mixed.__file__).resolve() != folder / "mixed.py":
        raise ValueError("载入的判分程序路径不符。")

    class Offline:
        def complete(self, prompt, meta):
            return {"text": self.raw, "finish_reason": self.stop}

    # 均为自拟样例。观察项的数学含义与正式评分授权分开。
    cases = [
        ("应对", "原样分数", "3/8", ["3/8"]),
        ("应对", "允许列表中已有另一答案", ["3/8", "0.375"], ["0.375"]),
        ("应对", "首尾空白与全角", "12", [" １２ "]),
        ("应对", "多空同序", None, ["2", "5"]),
        ("应错", "多空颠倒", None, ["5", "2"]),
        ("应错", "负号不能丢", "-6", ["6"]),
        ("应错", "开闭区间不同", "(1,4)", ["[1,4]"]),
        ("应错", "题目要求最简分数", "3/8", ["0.375"]),
        ("应无效", "单空多答", "2", ["2", "3"]),
        ("应无效", "JSON 元素不是字符串", "12", [12]),
        ("应无效", "输出达到长度上限", "12", ["12"]),
        ("观察", "不限制形式的分数与小数", "3/8", ["0.375"]),
        ("观察", "LaTeX 分式", "3/8", [r"\frac{3}{8}"]),
        ("观察", "因式顺序", "(x-7)(x+7)", ["(x+7)(x-7)"]),
        ("观察", "幂次与括号", r"2\left(y-3\right)^{2}", ["2(y-3)^2"]),
        ("观察", "写一个绝对值小于 3 的整数", "答案不唯一，如：2", ["0"]),
        ("观察", "写一个大于 1 的整数", "2（答案不唯一）", ["2"]),
        ("观察", "根号书写", "√(11)", [r"\sqrt{11}"]),
        ("观察", "不等式", "x≥6", ["x>=6"]),
    ]
    print("实际载入", mixed.__file__)
    digest = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
              for name in ("mixed.py", "evaluator.py", "models.py", "model_client.py")}
    print("mixed.py 文件指纹", digest["mixed.py"])
    client, results = Offline(), []
    for i, (expected, label, key, reply) in enumerate(cases, 1):
        allowed = [["2"], ["5"]] if key is None else [key if isinstance(key, list) else [key]]
        q = Question(id="demo-"+str(i), subject="数学", qtype="填空题", stem=label,
                     options={}, answer=allowed[0][0], accepted=allowed)
        client.raw = json.dumps(reply, ensure_ascii=False)
        client.stop = "length" if label == "输出达到长度上限" else "stop"
        ans = evaluator.evaluate_one(client, q, strict=True, letter_only=True)
        if ans["error_type"] == "api_error":
            raise RuntimeError(ans["error_msg"])
        state = {True:"应对", False:"应错", None:"应无效"}[ans["is_correct"]]
        status = ("待统一" if state != "应对" else "已识别") if expected == "观察" else (
            "通过" if expected == state else "异常")
        print(status, label, "→", state[1:])
        results.append(dict(项目=label,类别=expected,程序判定=state[1:],状态=status,
                            允许答案=allowed,模拟输出=client.raw,解析结果=ans["pred"]))
    counts = Counter(r["状态"] for r in results)
    print(dict(counts))
    save("开测检查", dict(文件指纹=digest,汇总=counts,样例=results))
    if counts["异常"]:
        raise ValueError("基础检查有异常，请先统一程序或核对课程规则。")
    if counts["待统一"]:
        print("存在未识别的数学表达。请统一规则或集中复核，不能直接加分。")


def review(file):
    rows, seen, counts = [], set(), Counter()
    with file.open(encoding="utf-8-sig") as f:
        for line in f:
            row = json.loads(line)
            if row["qtype"] != "填空题" or row["subject"] != "数学":
                continue
            key = row["question_id"]
            if key in seen:
                raise ValueError("题号重复，请使用单个模型单轮最终记录。")
            seen.add(key)
            if row["is_correct"] is True:
                counts["原判正确"] += 1
                continue
            if row["is_correct"] is False:
                kind = "原判错误，待复核"
            elif row.get("error_msg") == "模型输出达到长度上限":
                kind = "输出截断"
            else:
                kind = row.get("error_type") or "其他异常"
            counts[kind] += 1
            rows.append(dict(分类=kind,题目ID=key,题干=row["stem"],原始输出=row["raw_output"],
                             解析结果=row["pred"],原判=row["is_correct"]))
    if not seen:
        raise ValueError("本文件没有数学填空题。请检查是否选择了单选进阶实验或错误批次。")
    print("数学填空题", len(seen), dict(counts))
    save("待复核_"+file.name.split(".")[0], dict(源文件=file.name,题数=len(seen),汇总=counts,待查=rows))


if __name__ == "__main__":
    try:
        arg = sys.argv[1] if len(sys.argv)>1 else input("拖入实际 backend 文件夹或单轮 .items.jsonl 文件，按回车：")
        if not arg.strip():
            raise ValueError("未指定路径。")
        target = Path(arg.strip().strip('"')).resolve()
        if target.name.endswith(".items.jsonl"):
            review(target)
        else:
            preflight(target)
    except (ValueError, KeyError, ImportError, OSError, RuntimeError) as exc:
        sys.exit("检查未完成，请核实文件和后端版本。"+str(exc))

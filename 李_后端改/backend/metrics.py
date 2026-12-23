# -*- coding: utf-8 -*-
"""指标统计（CLI 用）：数值全部来自 stats.py，与 API 报告口径一致；这里只负责文本格式化。"""
from backend import stats


def _rate(ok, total):
    return f"{ok / total * 100:.1f}%" if total else "-"


def _fmt(value):
    return "-" if value is None else value


def summarize(results: list) -> dict:
    """逐题结果 → 汇总字典（键与 API 报告的 overall 一致，rate 为便于阅读的百分比字符串）。"""
    overall = stats.overall(results)
    by_diff = stats.group_rates(results, "difficulty") or (
        [{"name": "未标注", "correct": 0, "total": 0}] if results else [])
    by_kn = stats.group_rates(results, "knowledge") or (
        [{"name": "未标注", "correct": 0, "total": 0}] if results else [])
    return {
        **overall,
        "by_difficulty": {row["name"]: {"correct": row["correct"], "total": row["total"],
                                        "rate": _rate(row["correct"], row["total"])} for row in by_diff},
        "by_knowledge": {row["name"]: {"correct": row["correct"], "total": row["total"],
                                       "rate": _rate(row["correct"], row["total"])} for row in by_kn},
    }


def format_report(s: dict, model_name: str, top_knowledge: int = 8) -> str:
    ci = s.get("ci95")
    ci_text = f"（95% 置信区间 {ci[0] * 100:.1f}% ~ {ci[1] * 100:.1f}%）" if ci else ""
    lines = [
        "=" * 46,
        f"模型：{model_name}",
        f"题数：{s['total']}  有效计分：{s['scored']}  正确：{s['correct']}",
        f"全卷正确率：{_rate(s['correct'], s['total'])}{ci_text}",
        f"有效作答正确率：{_rate(s['correct'], s['scored'])}",
        f"有效作答率：{_rate(s['scored'], s['total'])}  "
        f"含无效作答正确率：{_rate(s['correct'], s['total'] - s['api_error'])}",
        f"无效输出：{s['invalid']}  接口错误：{s['api_error']}  截断：{s['truncated']}",
        f"延迟 P50/P95/平均：{_fmt(s['p50_latency_ms'])}/{_fmt(s['p95_latency_ms'])}/{_fmt(s['avg_latency_ms'])} ms"
        f"  tokens：{s['tokens_in']} in / {s['tokens_out']} out",
        "-" * 46,
        "分难度：",
    ]
    if set(s["by_difficulty"]) <= {"未标注"}:
        lines.append("  （题库无难度字段）")
    for k, v in s["by_difficulty"].items():
        if k == "未标注":
            continue
        lines.append(f"  {k:<12} {v['correct']}/{v['total']}  {v['rate']}")
    lines.append("分知识点（Top {}）：".format(top_knowledge))
    if set(s["by_knowledge"]) <= {"未标注"}:
        lines.append("  （题库无知识点字段）")
    for k, v in list(s["by_knowledge"].items())[:top_knowledge]:
        if k == "未标注":
            continue
        lines.append(f"  {k[:20]:<22} {v['correct']}/{v['total']}  {v['rate']}")
    if s.get("api_error_kinds"):
        lines.append("接口错误分类：" + "，".join(f"{k} {v}" for k, v in s["api_error_kinds"].items()))
    lines.append("=" * 46)
    return "\n".join(lines)

"""按提交的任务 ID 核对一次同卷评测。进度仅代表选定学科的无图单选题。"""
from backend import registry
from backend.runner import FINAL_STATUSES


def roster_for(stage):
    registry.validate()
    models = registry.list_models()
    if stage == "baseline":
        return {m["id"]: m for m in models if m["baseline"]}
    return {m["id"]: m for m in models if m.get("task") == "task1"}


def progress(manager, run_ids, stage="task1"):
    def summary(run):
        return manager.report(run["run_id"])["comparison"]["reason"]

    runs = [get_run(manager, rid) for rid in run_ids]
    return check_scope(runs, stage, roster_for(stage), summary)


def get_run(manager, run_id):
    run = manager.store.get_run(run_id)
    if not run:
        raise KeyError(run_id)
    # 多模型汇总时只保留元数据和题号，避免同时持有多份完整题干。
    run.pop("_questions", None)
    return run


def check_scope(runs, stage, roster, result_reason):
    baseline = stage == "baseline"
    selected = {}
    paper = protocol = dataset = None
    for run in runs:
        mid = run["model_id"]
        if mid not in roster:
            raise ValueError("请选择当前评测名单中的模型")
        if mid in selected:
            raise ValueError("同一模型只能选一个任务，补测后请选择新任务 ID")
        if selected and (paper, protocol) != (run.get("paper_id"), run.get("protocol_id")):
            raise ValueError("任务的试卷或评测协议不同，请按同一批次分别查看")
        scope = run.get("dataset")
        if scope and dataset and any(scope.get(k) != dataset.get(k) for k in ("subject", "eligible", "version")):
            raise ValueError("任务冻结的题库范围或版本不同，请分别查看")
        paper, protocol = run.get("paper_id"), run.get("protocol_id")
        selected[mid] = run
        dataset = dataset or scope

    rows = []
    completed_sizes = set()
    full_count = local_count = 0
    for mid, model in roster.items():
        run = selected.get(mid, {})
        group = model.get("task1_group")
        size = model.get("parameters_b")
        scope = run.get("dataset") or {}
        local_recorded = (run.get("deployment") or {}).get("kind") == "local"
        reason = "no_run"
        if run:
            if not run.get("benchmark"):
                reason = "not_benchmark"
            elif not (run.get("strict") and run.get("letter_only") and paper and protocol):
                reason = "unverified_protocol"
            elif not scope:
                reason = "unknown_scope"
            elif not (scope.get("eligible") == scope.get("selected") == run["total"]):
                reason = "sample_only"
            elif not baseline and (not group or (group, size) != (run.get("task1_group"), run.get("parameters_b"))):
                reason = "unverified_group"
            elif run["status"] not in FINAL_STATUSES:
                reason = "incomplete"
            else:
                reason = result_reason(run)
        full_result = reason is None
        if full_result:
            full_count += 1
        if full_result and not baseline:
            if group == "qwen3.5":
                completed_sizes.add(size)
            elif local_recorded:
                local_count += 1
            else:
                reason = "local_deployment_unconfirmed"
        rows.append({"model_id": mid, "name": model["name"], "group": group, "parameters_b": size,
                     "enabled": model["enabled"], "run_id": run.get("run_id"), "status": run.get("status"),
                     "done": run.get("done"), "total": run.get("total"), "full_result": full_result,
                     "local_recorded": local_recorded, "reason": reason})

    ready = (full_count == len(registry.BASELINE_IDS) if baseline else
             completed_sizes == {0.8, 2, 4, 9, 27} and local_count >= 5)
    return {"stage": stage, "paper_id": paper, "protocol_id": protocol, "dataset": dataset,
            "selected_runs": len(selected), "full_results": full_count,
            "qwen_sizes_completed": sorted(completed_sizes), "open_local_completed": local_count,
            "scope_ready": ready,
            "models": rows}

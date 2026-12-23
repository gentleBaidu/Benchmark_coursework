# -*- coding: utf-8 -*-
"""FastAPI 接口层，接口契约见 后端核心/接口说明_给前端.md。

环境变量：
  BENCHMARK_RUN_STORE   local（默认，本地 JSON）/ postgres（评测三张表）
  BENCHMARK_API_TOKEN   设置后，除 /api/health 外的接口都要带请求头 X-API-Token
  BENCHMARK_CORS_ORIGINS  逗号分隔的前端地址白名单；留空则允许所有来源（仅本机演示用）
  BENCHMARK_MAX_QUEUE   排队任务上限，默认 20
  BENCHMARK_MAX_TRUNCATED_RATE  截断率超过该值的任务不进入正式对比，默认 0.05
  BENCHMARK_MIN_VALID_RATE  正式对比最低有效输出比例，默认只拦截全无效
  BENCHMARK_DEMO=1  隔离的离线演示模式
  BENCHMARK_AUTO_RESUME=1  重启时续跑未主动取消的任务，会重新调用对应服务
"""
import json
import re
from backend import submission, official
import logging
import os
import secrets
from contextlib import asynccontextmanager, contextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from backend import experiments, PROJECT_DIR, course_report, coverage, demo, registry, task1
from backend.db_repo import subject_stats
from backend.evaluator import evaluate_one
from backend.models import Question
from backend.model_client import MockClient, error_kind
from backend.runner import EVALUATION_SCOPE, FINAL_STATUSES, RunBusy, RunManager, now
from backend.store import LocalRunStore, public_run

BACKEND_VERSION = "0.5.0"
DEMO_MODE = os.getenv("BENCHMARK_DEMO", "").strip().lower() in ("1", "true", "yes")
logger = logging.getLogger("benchmark.api")


def _make_store():
    if DEMO_MODE:
        return LocalRunStore(str(PROJECT_DIR / "数据" / "模拟任务"))
    mode = os.environ.get("BENCHMARK_RUN_STORE", "local").strip().lower()
    if mode == "local":
        return LocalRunStore()
    if mode == "postgres":
        from backend.db_store import DbRunStore
        return DbRunStore()
    raise ValueError("BENCHMARK_RUN_STORE 必须为 local 或 postgres")


store = _make_store()
manager = RunManager(store, demo_mode=DEMO_MODE)


@asynccontextmanager
async def lifespan(app):
    # 启动自检：模型配置写坏直接拒绝启动；上次残留的任务不会再有人推进，统一标记为失败
    try:
        if not manager.demo_mode:
            registry.validate()
    except registry.ConfigError as e:
        raise RuntimeError(f"models.json 配置错误，服务拒绝启动：{e}") from e
    interrupted = []
    count = store.fail_stale("服务重启，任务中断", interrupted=interrupted)
    logger.info("服务启动，清理中断任务 %d 个", count)
    if os.getenv("BENCHMARK_AUTO_RESUME", "").strip() == "1":
        for rid in interrupted:
            try:
                resumed = _resume(rid)
                logger.info("恢复中断任务 %s，新任务 %s", rid, resumed["run_id"])
            except HTTPException as exc:
                logger.warning("中断任务 %s 未自动恢复，状态码 %s", rid, exc.status_code)
            except Exception:
                logger.exception("中断任务 %s 恢复异常", rid)
    yield
    logger.info("服务停止")


def _cors_origins() -> list:
    raw = os.environ.get("BENCHMARK_CORS_ORIGINS", "")
    return [o.strip() for o in raw.split(",") if o.strip()] or ["*"]


app = FastAPI(title="课程文字题库评测后端", version=BACKEND_VERSION, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),   # 单机演示放开；联机时用 BENCHMARK_CORS_ORIGINS 收紧
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def token_guard(request: Request, call_next):
    """配置了 BENCHMARK_API_TOKEN 时，校验 X-API-Token（健康检查除外）。"""
    expected = os.environ.get("BENCHMARK_API_TOKEN", "").strip()
    path = request.url.path
    if expected and path.startswith("/api/") and path != "/api/health":
        if request.headers.get("X-API-Token", "") != expected:
            return Response(content='{"detail":"无效或缺少 X-API-Token"}', status_code=401,
                            media_type="application/json")
    return await call_next(request)


def _csv_response(payload: tuple) -> Response:
    body, media_type, filename = payload
    # utf-8-sig：带 BOM，Excel 直接打开不乱码
    headers = {"Content-Disposition": f"attachment; filename={filename}"}
    if media_type.startswith("text/csv"):
        return Response(content="\ufeff" + body, media_type=media_type, headers=headers)
    return Response(content=body, media_type=media_type, headers=headers)


class RunCreate(BaseModel):
    model_id: str
    subject: str = Field(description="全库填写 all，或指定学科代码")
    difficulty: str = ""
    sample_size: int | None = Field(default=None, ge=1)
    full_dataset: bool = False
    temperature: float | None = Field(default=None, ge=0, le=2)
    thinking: bool | None = None
    strict: bool | None = None
    replay_run_id: str | None = Field(default=None, min_length=1, max_length=80)
    benchmark: bool | None = None
    retry_failed: bool = False
    seed: int | None = Field(default=None, ge=0, le=2 ** 31 - 1)
    shuffle_options: bool = False
    concurrency: int | None = Field(default=None, ge=1, le=16)


class RunBatch(BaseModel):
    """一次给多个模型建同一套题的任务（第一个任务定题集，其余沿用其题目快照）。"""
    model_ids: list[str] = Field(min_length=1, max_length=20)
    subject: str = Field(description="全库填写 all，或指定学科代码")
    sample_size: int | None = Field(default=None, ge=1)
    full_dataset: bool = False
    temperature: float | None = Field(default=None, ge=0, le=2)
    concurrency: int | None = Field(default=None, ge=1, le=16)
    benchmark: bool = True
    seed: int | None = Field(default=None, ge=0, le=2 ** 31 - 1)
    shuffle_options: bool = False
    thinking: bool | None = None


@contextmanager
def _run_errors():
    try:
        yield
    except RunBusy as e:
        raise HTTPException(status_code=409, detail=str(e))
    except KeyError as e:
        raise HTTPException(status_code=404, detail=f"模型不存在：{e}")
    except registry.ConfigError as e:
        raise HTTPException(status_code=503, detail=f"模型配置错误：{e}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("创建任务失败")
        raise HTTPException(status_code=503, detail="创建任务失败，请查看服务日志")


@app.get("/api/health")
def health():
    """自检：题库、结果存储、模型配置与密钥、调度队列。"""
    try:
        if not manager.demo_mode:
            subject_stats()
        database = {"status": "skipped" if manager.demo_mode else "ok"}
    except Exception:
        database = {"status": "error", "detail": "题库连接异常"}
    models = registry.list_models(demo_mode=manager.demo_mode)
    storage = store.health()
    config_error = "" if manager.demo_mode else registry.config_error()
    return {
        "status": "ok" if database["status"] != "error" and storage["status"] == "ok" and not config_error else "degraded",
        "demo_mode": manager.demo_mode,
        "version": BACKEND_VERSION,
        "database": database,
        "storage": {"status": storage["status"], "mode": storage.get("mode")},
        "models": {
            "total": len(models),
            "usable": [m["id"] for m in models if m["enabled"]],
            "verified": [m["id"] for m in models if m["service_status"] == "verified"],
            "config_error": config_error,
        },
        "scheduler": manager.status(),
    }


@app.get("/api/subjects")
def get_subjects():
    try:
        rows = demo.subjects() if manager.demo_mode else subject_stats()
        result = {"subjects": rows, "demo_mode": manager.demo_mode, "evaluation_scope": EVALUATION_SCOPE}
        if not manager.demo_mode and rows and "by_type" in rows[0]:
            result["all_subjects"] = dict(code="all", name="全部学科", total=sum(r["total"] for r in rows),
                                          by_type={t: sum(r["by_type"].get(t, 0) for r in rows)
                                                   for t in submission.QTYPE_CN})
        return result
    except Exception:
        logger.exception("题库统计查询失败")
        raise HTTPException(status_code=503, detail="题库暂不可用")


@app.get("/api/models")
def get_models():
    return {"models": registry.list_models(demo_mode=manager.demo_mode), "demo_mode": manager.demo_mode,
            "config_error": "" if manager.demo_mode else registry.config_error()}


@app.get("/api/dataset/coverage")
def dataset_coverage():
    """只核对当前可评测题库与清单，不能据此认定任务已完成。"""
    try:
        if manager.demo_mode:
            return {"verified": False, "reason": "demo_mode", "dataset_version": "demo-v1", "subjects": []}
        return coverage.live_coverage()
    except coverage.ManifestError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("题库覆盖核验失败")
        raise HTTPException(status_code=503, detail="题库暂不可用")


@app.get("/api/baseline/progress")
def baseline_progress(run_id: list[str] | None = Query(default=None, max_length=2)):
    return _progress(run_id, "baseline")


@app.get("/api/task1/progress")
def task1_progress(run_id: list[str] | None = Query(default=None, max_length=20)):
    """留空返回模型清单；传入一组同卷任务 ID 核对该试卷的完成情况。"""
    return _progress(run_id, "task1")


def _progress(run_id, stage):
    if manager.demo_mode:
        raise HTTPException(status_code=409, detail="离线演示没有正式评测进度")
    try:
        return task1.progress(manager, run_id or [], stage)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"任务不存在：{exc.args[0]}")
    except registry.ConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


class CourseSelection(BaseModel):
    stage: Literal["baseline", "task1"]
    run_ids: list[str] = Field(min_length=2, max_length=400)


@app.post("/api/course/report")
def course_summary(body: CourseSelection):
    """只读汇总已完成的正式任务。不会推理、创建任务或访问当前题库。"""
    if manager.demo_mode:
        raise HTTPException(status_code=409, detail="离线演示不参与课程汇总")
    try:
        return course_report.build(manager, body.stage, body.run_ids)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"任务不存在：{exc.args[0]}")
    except (registry.ConfigError, coverage.ManifestError) as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/course/export")
def course_export(body: CourseSelection):
    return _csv_response(course_report.export(course_summary(body)))


@app.post("/api/models/{model_id}/probe")
def probe_model(model_id: str):
    """用固定历史题从后端试调已登记的模型，无需读取题库或创建任务。"""
    if manager.demo_mode:
        raise HTTPException(status_code=409, detail="离线演示禁止调用模型服务")
    try:
        config = registry.get_model(model_id)
        client = registry.build_client(model_id, temperature=0, thinking=False)
    except KeyError:
        raise HTTPException(status_code=404, detail="模型不存在")
    except registry.ConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if isinstance(client, MockClient):
        raise HTTPException(status_code=400, detail="联调需要真实模型服务")
    question = Question(id="probe-history", subject="历史", stem="辛亥革命爆发于哪一年？",
                        options={"A": "1840年", "B": "1911年", "C": "1919年", "D": "1949年"}, answer="B")
    client.max_retries = 0
    result = evaluate_one(client, question, strict=True, letter_only=True)
    valid = bool(result["pred"])
    response = {"model_id": model_id, "model": client.model, "checked_at": now(),
            "http_status": result["http_status"], "latency_ms": result["latency_ms"],
            "valid_option": valid, "answer": result["pred"] if valid else None,
            "correct": result["is_correct"] if valid else None,
            "error": error_kind(result["error_msg"]) or result["error_type"] or None}
    registry.record_probe(config, response)
    return response


@app.post("/api/runs", status_code=202)
def create_run(body: RunCreate):
    with _run_errors():
        return manager.create(**body.model_dump())


def _prepare_batch(body):
    prepared, errors = [], []
    seed = body.seed if body.seed is not None else secrets.randbelow(2 ** 31)
    benchmark = body.benchmark if "benchmark" in body.model_fields_set or not manager.demo_mode else False
    for model_id in dict.fromkeys(body.model_ids):
        source = prepared[0] if prepared else None
        try:
            with _run_errors():
                prepared.append(manager.prepare(
                    model_id, body.subject, None if source else body.sample_size,
                    benchmark=benchmark, thinking=body.thinking, temperature=body.temperature,
                    concurrency=body.concurrency, batch_source=source,
                    replay_run_id=source[0]["run_id"] if source else None, seed=seed,
                    full_dataset=not source and body.full_dataset, shuffle_options=not source and body.shuffle_options))
        except HTTPException as e:
            errors.append({"model_id": model_id, "status_code": e.status_code, "detail": e.detail})
            if e.status_code == 503:
                raise
    return seed, prepared, errors


@app.post("/api/runs/preflight")
def preflight(body: RunBatch):
    """只读检查配置、题量、评测协议与当前队列容量，不发送推理请求。"""
    seed, prepared, errors = _prepare_batch(body)
    slots = manager.status()["available_slots"]
    first = prepared[0][0] if prepared else {}
    return {"seed": seed, "ready": bool(prepared) and not errors and len(prepared) <= slots,
            "available_slots": slots, "models": [run["model_id"] for run, _ in prepared],
            "errors": errors, "total": first.get("total"), "paper_id": first.get("paper_id"),
            "protocol_id": first.get("protocol_id")}


@app.post("/api/runs/batch", status_code=202)
def create_runs(body: RunBatch):
    seed, prepared, errors = _prepare_batch(body)
    if not prepared:
        if len(errors) == 1:
            raise HTTPException(status_code=errors[0]["status_code"], detail=errors[0]["detail"])
        raise HTTPException(status_code=400, detail=errors)
    if len(prepared) > manager.status()["available_slots"]:
        raise HTTPException(status_code=409, detail="当前队列无法容纳本批次，请稍后重试")
    created = []
    for run, job in prepared:
        try:
            with _run_errors():
                result = manager.enqueue(run, job)
            created.append({"model_id": run["model_id"], "run_id": result["run_id"], "status": result["status"]})
        except HTTPException as exc:
            if not created:
                raise
            errors.append({"model_id": run["model_id"], "status_code": exc.status_code, "detail": exc.detail})
    return {"seed": seed, "runs": created, "errors": errors}


@app.post("/api/runs/{run_id}/resume", status_code=202)
def resume_run(run_id: str):
    """保留来源任务，沿用冻结试卷，仅补请求失败及未完成的题目。"""
    return _resume(run_id)


def _resume(run_id):
    source = store.get_summary(run_id)
    if not source:
        raise HTTPException(status_code=404, detail="任务不存在")
    if not public_run(source)["can_retry"]:
        raise HTTPException(status_code=409, detail="任务未结束或没有待补测题目")
    with _run_errors():
        return manager.create(source["model_id"], source["subject_code"], None,
                              replay_run_id=run_id, retry_failed=True, concurrency=source.get("concurrency"))


@app.get("/api/runs")
def list_runs(page: int = 1, size: int = 10,
              status: str = Query(default="", pattern="^(|pending|running|cancelling|succeeded|failed|cancelled)$")):
    page, size = max(page, 1), min(max(size, 1), 100)
    total, items = store.list_runs(page=page, size=size, status=status)
    return {"total": total, "page": page, "size": size, "items": items}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    run = store.get_summary(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="任务不存在")
    result = public_run(run)
    result["queue_position"] = manager.position(run_id)    # 0 = 执行中，None = 未在队列
    return result


@app.delete("/api/runs/{run_id}")
def delete_run(run_id: str):
    run = store.get_summary(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="任务不存在")
    if run.get("status") not in FINAL_STATUSES:
        raise HTTPException(status_code=409, detail="任务未结束，请先取消再删除")
    try:
        store.delete_run(run_id)
    except NotImplementedError as e:
        raise HTTPException(status_code=403, detail=str(e))
    return {"run_id": run_id, "deleted": True}


class ExperimentRequest(BaseModel, extra="forbid"):
    kind: Literal["stability", "robustness"]
    rounds: int | None = Field(None, ge=2, le=26)
    sample_size: int | None = Field(None, ge=1)
    seed: int = Field(42, ge=0, le=2**31-1)


@app.post("/api/runs/{run_id}/experiments", status_code=202)
def start_experiment(run_id: str, body: ExperimentRequest):
    """以原任务为第 1 轮，新轮次都会重新请求模型。"""
    with _run_errors():
        try:
            return experiments.start(manager, run_id, **body.model_dump())
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc


@app.get("/api/experiments/{run_id}")
def experiment_report(run_id: str, page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=500)):
    """用任一实验子任务 ID 查询整组进度、配对指标和逐题答案。"""
    try:
        return experiments.report(store, run_id, page, size)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/runs/{run_id}/report")
def get_report(run_id: str):
    try:
        return manager.report(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="任务不存在")


@app.get("/api/runs/{run_id}/regrade")
def regrade_run(run_id: str):
    """用当前判分规则重解析已存的原始输出，返回新旧口径差异（不修改原任务）。"""
    try:
        return manager.regrade(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="任务不存在")


@app.get("/api/runs/{run_id}/export")
def export_run(run_id: str, fmt: str = Query(default="csv", pattern="^(csv|jsonl)$"),
               filter: str = Query(default="all", pattern="^(all|wrong|invalid|api_error|truncated)$")):
    try:
        return _csv_response(manager.export_items(run_id, fmt, filter))
    except KeyError:
        raise HTTPException(status_code=404, detail="任务不存在")


@app.post("/api/official/runs")
def create_official_run(model_id: str):
    """冻结完整测试卷，题号与模型配置通过核验后才入队。"""
    with _run_errors():
        run, job = manager.prepare(model_id=model_id, subject="all", sample_size=None,
                                   full_dataset=True, strict=True, benchmark=True,
                                   seed=42, thinking=False, temperature=0, concurrency=1)
        official.check_run(run)
        return manager.enqueue(run, job)


@app.get("/api/official/runs/{run_id}/predictions")
def official_predictions(run_id: str):
    """校验冻结试卷及逐题分数后导出正式 JSON。"""
    snapshot = manager.store.get_snapshot(run_id)
    if not snapshot:
        raise HTTPException(404, "任务不存在")
    try:
        payload = official.export(snapshot)
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(409, str(exc)) from exc
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", f"Predictions_{payload['model_id']}_{run_id}.json")
    return Response(json.dumps(payload,ensure_ascii=False),media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/runs/{run_id}/predictions")
def export_predictions(run_id: str):
    """按原题号导出本轮课程 JSON，包含未作答题和独立汇总。"""
    snapshot = manager.store.get_snapshot(run_id)
    if not snapshot:
        raise HTTPException(404, "任务不存在")
    try:
        payload = submission.build(snapshot)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", f"Predictions_{payload['model_id']}_{run_id}.json")
    return Response(json.dumps(payload, ensure_ascii=False), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/comparisons/common-valid")
def common_valid(run_id: list[str] = Query(min_length=2, max_length=20)):
    """同卷各轮共同有效题的成绩和各轮缺失数。"""
    try:
        return submission.common(manager.store, run_id)
    except KeyError:
        raise HTTPException(404, "任务不存在")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/runs/{run_id}/audit")
def audit_run(run_id: str):
    """导出任务过程与质量检查记录，排除密钥、服务地址、题干和原始输出。"""
    try:
        return _csv_response(manager.export_audit(run_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="任务不存在")


@app.get("/api/comparisons")
def compare_runs(run_id: list[str] = Query(min_length=2)):
    try:
        return manager.compare(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"任务不存在：{exc.args[0]}")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.get("/api/comparisons/export")
def export_comparison(run_id: list[str] = Query(min_length=2)):
    try:
        return _csv_response(manager.export_comparison(run_id))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"任务不存在：{exc.args[0]}")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.get("/api/runs/{run_id}/items")
def get_items(run_id: str, page: int = 1, size: int = 20, only_wrong: bool = False,
              filter: str = Query(default="all", pattern="^(all|wrong|invalid|api_error|truncated)$")):
    if not store.get_summary(run_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    return manager.items(run_id, page=max(page, 1), size=min(max(size, 1), 100),
                         only_wrong=only_wrong, filter=filter)


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str):
    try:
        status = manager.cancel(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="任务不存在")
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"run_id": run_id, "status": status}

# -*- coding: utf-8 -*-
"""任务调度：创建任务、排队执行、进度落盘、取消、报告、对比、导出、离线重判。

同一时刻只执行一个任务（保护本地模型不被打爆），其余任务在队列里等待，状态仍为 pending。
"""
import csv
import hashlib
import io
import json
import logging
import os
import random
import secrets
import threading
import time
from collections import deque
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from backend import demo, registry, stats
from backend import mixed
from backend import bank
from backend.db_repo import UNIFIED, QUESTION_TABLE, load_from_db, subject_stats
from backend.evaluator import (GRADING_VERSION, PROMPT_VERSION, TRUNCATED_OUTPUT, _letter_text_fallback,
                               normalize_output, parse_answer_detail, run_eval)
from backend.model_client import MockClient, SYSTEM_PROMPT, MIXED_PROMPT
from backend.models import SUBJECT_CN, Question, to_subject_code

TZ = timezone(timedelta(hours=8))
logger = logging.getLogger("benchmark.runner")
FINAL_STATUSES = {"succeeded", "failed", "cancelled"}
EVALUATION_SCOPE = "单选题、多选题、填空题" if UNIFIED else "无图单选题"
ITEM_FILTERS = ("all", "wrong", "invalid", "api_error", "truncated")
EXPORT_COLUMNS = ["question_id", "subject", "stem", "options", "gold", "pred", "is_correct",
                  "error_type", "error_msg", "output_truncated", "parse_rule", "latency_ms",
                  "tokens_in", "tokens_out", "raw_output", "prompt"]


def now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def fingerprint(value) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _rate_setting(name, default):
    try:
        value = float(os.getenv(name, default))
        return value if 0 <= value <= 1 else default
    except ValueError:
        return default


def max_truncated_rate() -> float:
    return _rate_setting("BENCHMARK_MAX_TRUNCATED_RATE", 0.05)


class RunBusy(Exception):
    pass


def _shuffle_options(question: Question, rng: random.Random) -> Question:
    """打乱选项内容在 A/B/C… 上的位置，并同步重算答案字母。"""
    if question.qtype == "填空题":
        return question
    labels = sorted(question.options)
    order = labels.copy()
    rng.shuffle(order)
    if order == labels:
        order = order[1:] + order[:1]
    shuffled = {key: question.options[old] for key, old in zip(labels, order)}
    answer = "".join(sorted(labels[order.index(key)] for key in question.answer))
    data = asdict(question)
    data.update(options=shuffled, answer=answer)
    return Question(**data)


class RunManager:
    def __init__(self, store, max_queue: int = None, *, demo_mode=False):
        self.store = store
        self.demo_mode = demo_mode
        self.max_queue = max_queue if max_queue is not None else int(os.environ.get("BENCHMARK_MAX_QUEUE", "20"))
        self._lock = threading.RLock()
        self._jobs = {}            # run_id -> job（排队中或执行中）
        self._queue = deque()
        self._running_id = None
        self._cancel = None
        self._worker = None

    # ---------- 创建 ----------
    def create(self, *args, **kwargs) -> dict:
        return self.enqueue(*self.prepare(*args, **kwargs))

    def prepare(self, model_id: str, subject: str, sample_size: int | None,
               temperature: float = None, concurrency: int = None,
               difficulty: str = "", thinking: bool = None,
               strict: bool | None = None, replay_run_id: str | None = None,
               benchmark: bool | None = None, retry_failed: bool = False,
               seed: int | None = None, shuffle_options: bool = False, full_dataset: bool = False,
               *, batch_source=None) -> tuple:
        """只准备任务，不写入存储，不调用模型。同批任务共享冻结试卷。"""
        if difficulty:
            raise ValueError("题库暂无难度字段，暂不支持按难度筛选")

        if retry_failed and not replay_run_id:
            raise ValueError("补测必须提供来源任务 ID")
        if full_dataset and (sample_size is not None or replay_run_id):
            raise ValueError("全量取题不能同时指定抽题数量或复跑来源")

        code = to_subject_code(subject)
        if UNIFIED:
            code = {"全部": "all", "全部学科": "all", "道德与法治": "politics"}.get(code, code)
        if not code:
            raise ValueError("学科不能为空")
        original, retained = {}, {}
        if replay_run_id:
            if retry_failed:
                snapshot = self.store.get_snapshot(replay_run_id)
                if not snapshot or snapshot["run"]["status"] not in FINAL_STATUSES:
                    raise ValueError("补测来源任务必须已结束")
                original = snapshot["run"]
                retained = {item["question_id"]: item for item in snapshot["items"]
                            if item["error_type"] != "api_error"}
            elif batch_source:
                original = batch_source[0]
            else:
                original = self.store.get_paper_run(replay_run_id)
            if not original or not original.get("_questions"):
                raise ValueError("来源任务不存在或没有可复用的题目快照")
            if not batch_source and original.get("paper_id") and fingerprint(original["_questions"]) != original["paper_id"]:
                raise ValueError("冻结试卷内容与原任务不符")
            if retry_failed:
                item_ids = [item["question_id"] for item in snapshot["items"]]
                if len(set(item_ids)) != len(item_ids) or not set(item_ids).issubset(q["id"] for q in original["_questions"]):
                    raise ValueError("原任务存在重复或未知题号，无法安全补测")
            if original.get("subject_code") != code:
                raise ValueError("复跑学科必须与来源任务一致")
            picked = batch_source[1]["questions"] if batch_source else [Question(**q) for q in original["_questions"]]
            if sample_size is not None and sample_size != len(picked):
                raise ValueError("复跑题量必须与来源任务一致")
            if shuffle_options:
                raise ValueError("复跑任务沿用来源任务的选项顺序，不能单独打乱")

        benchmark = original.get("benchmark", False) if benchmark is None else benchmark
        if benchmark and model_id == "mock":
            raise ValueError("正式评测需要选择真实模型")
        if strict is None:
            strict = benchmark or original.get("strict", False)
        if benchmark and not strict:
            raise ValueError("正式评测使用严格判分")
        if benchmark or retry_failed:
            temperature = original.get("temperature") if temperature is None else temperature
            thinking = original.get("thinking") if thinking is None else thinking
        if self.demo_mode and (model_id != "mock" or benchmark):
            raise ValueError("离线演示仅允许 mock 模拟任务")
        model = registry.DEFAULT_MODEL if self.demo_mode else registry.get_model(model_id)
        course = registry.course_model(model)
        if benchmark and model.get("provider") in ("local", "mock"):
            raise ValueError("正式评测需要选择真实模型")
        if benchmark:
            if temperature is None:
                temperature = model.get("temperature", 0) if course else 0.1
            thinking = False if thinking is None else thinking
        client = MockClient() if self.demo_mode else registry.build_client(model_id, temperature, thinking)
        if concurrency is None and benchmark and course:
            concurrency = original.get("concurrency")
        concurrency = concurrency if concurrency is not None else model.get("concurrency", None)
        concurrency = max(1, min(int(concurrency or 4), 16))

        if not replay_run_id:
            if self.demo_mode:
                questions = demo.questions(code)
            elif not (UNIFIED and code == "all") and code not in SUBJECT_CN and not any(row["code"] == code for row in subject_stats()):
                raise ValueError(f"未知学科：{subject}")
            else:
                questions = load_from_db(subject=code, limit=0, skip_images=True)
            if not questions:
                raise ValueError("该学科没有可用题目")
            if len({q.id for q in questions}) != len(questions):
                raise ValueError("题库包含重复题号，请先核对数据")
            if full_dataset or (self.demo_mode and sample_size is None):
                sample_size = len(questions)
            elif sample_size is None:
                sample_size = 100
            if sample_size <= 0:
                raise ValueError("sample_size 必须大于 0")
            if sample_size > len(questions):
                raise ValueError(f"题量超过可用题数（最多 {len(questions)}）")
            dataset = {
                "source": "demo" if self.demo_mode else QUESTION_TABLE, "subject": code, "scope": EVALUATION_SCOPE,
                "split": None if self.demo_mode or not UNIFIED else bank.SPLIT,
                "version": "demo-v1" if self.demo_mode else os.environ.get("BENCHMARK_DATASET_VERSION", "").strip() or None,
                "eligible": len(questions), "selected": sample_size, "frozen_at": now(),
                "mode": "full" if full_dataset else "sample",
            }
            rng = random.Random(seed) if seed is not None else random
            picked = list(questions) if full_dataset else rng.sample(questions, sample_size)
            picked.sort(key=lambda q: q.id)
            if shuffle_options:
                rng = random.Random(seed if seed is not None else 0)
                picked = [_shuffle_options(q, rng) for q in picked]
        else:
            # 历史任务可能没有取题时的分母；复跑不能用今天的库补写历史口径。
            dataset = original.get("dataset")
            if ((dataset or {}).get("source") == "demo") != self.demo_mode:
                raise ValueError("演示任务与正式题库任务不能相互复跑")

        sample_size = len(picked)
        run_id = "r_" + datetime.now(TZ).strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(8)
        extra_body = getattr(client, "extra_body", {})
        questions = original["_questions"] if batch_source else [asdict(q) for q in picked]
        model_version = getattr(client, "name", model_id)
        api_base = getattr(client, "base_url", None)
        deployment = model.get("deployment") or {}
        # 课程正式对比还要核对输出上限、并发和字母判分模式。
        max_tokens = extra_body.get("max_tokens", getattr(client, "max_tokens", None))
        protocol = {
            "grading_version": GRADING_VERSION,
            "prompt_version": PROMPT_VERSION,
            "strict": strict,
            "temperature": extra_body.get("temperature", getattr(client, "temperature", None)),
            "effective_thinking": (extra_body.get("thinking") or {}).get("type"),
            "option_order": original.get("option_order", "original") if replay_run_id else
                            ("shuffled" if shuffle_options else "original"),
        }
        if benchmark and thinking and protocol["effective_thinking"] != "enabled":
            raise ValueError("该模型未提供可设置的思考模式")
        comparison_parameters = dict(extra_body)
        if course:
            # 部署方核实的原生非思考模式与显式关闭思考使用同一口径。其他附加参数仍须相同。
            if extra_body.get("reasoning_effort") == "none":
                protocol["effective_thinking"] = "disabled"
                comparison_parameters.pop("reasoning_effort")
            if extra_body.get("thinking") == {"type": "disabled"}:
                comparison_parameters.pop("thinking")
            if ("thinking" not in extra_body and "reasoning_effort" not in extra_body
                    and model.get("thinking_default") == "disabled"):
                protocol["effective_thinking"] = "disabled"
        protocol_settings = {**protocol, "system_prompt": SYSTEM_PROMPT, "model_parameters": comparison_parameters}
        if any(q.qtype in ("多选题", "填空题") for q in picked):
            protocol.update(grading_version="mixed-v1", prompt_version="mixed-v1")
            protocol_settings.update(protocol, mixed_prompt=MIXED_PROMPT)
        letter_only = bool(benchmark and course)
        if course:
            protocol_settings.update(max_tokens=max_tokens, concurrency=concurrency, letter_only=letter_only)
        protocol_id = fingerprint(protocol_settings)
        if batch_source and benchmark and protocol_id != original["protocol_id"]:
            raise ValueError("与本批次正式评测协议不符，请检查输出上限、并发和思考设置")
        paper_id = original["paper_id"] if batch_source else fingerprint(questions)
        run = {
            "run_id": run_id,
            "model_id": model_id,
            "model_name": model["name"],
            "subject": "全部学科" if code == "all" else SUBJECT_CN.get(code, code),
            "subject_code": code,
            "difficulty": difficulty,
            "thinking": thinking,
            **protocol,
            "letter_only": letter_only,
            "max_tokens": max_tokens,
            "model_version": model_version,
            "deployment": deployment,
            "dataset": dataset,
            "task1_group": model.get("task1_group"),
            "parameters_b": model.get("parameters_b"),
            "model_parameters": extra_body,
            "paper_id": paper_id,
            "protocol_id": protocol_id,
            "benchmark": benchmark,
            "evaluation_scope": EVALUATION_SCOPE,
            "replay_run_id": replay_run_id,
            "retry_failed": retry_failed,
            "seed": seed if not replay_run_id else original.get("seed"),
            "concurrency": concurrency,
            "price_per_1m": model.get("price_per_1m") if isinstance(model, dict) else None,
            "sample_size": sample_size,
            "total": sample_size,
            "status": "pending",
            "done": 0, "correct": 0, "invalid": 0, "api_error": 0,
            "accuracy": None, "avg_latency_ms": None,
            "tokens_in": 0, "tokens_out": 0,
            "error_msg": "",
            "created_at": now(), "started_at": None, "finished_at": None,
            "_question_ids": original["_question_ids"] if batch_source else [q.id for q in picked],
            "_questions": questions,
            "_provider": "mock" if model_id == "mock" else model.get("provider", "openai"),
            "_api_base": api_base,
            "_model_endpoint_id": fingerprint([model_id, model_version, api_base, deployment]
                                              if deployment else [model_id, model_version, api_base]),
        }
        if retry_failed:
            if course and extra_body != original.get("model_parameters", {}):
                raise ValueError("补测须沿用来源任务的模型参数")
            if any(run[key] != original.get(key) for key in
                   ("_model_endpoint_id", "protocol_id", "paper_id", "benchmark")):
                raise ValueError("补测须沿用来源任务的模型、题集和评测设置")
            if len(retained) == sample_size:
                raise ValueError("来源任务没有需要补测的题目")
        cancel = threading.Event()
        job = {"run_id": run_id, "questions": picked, "client": client, "concurrency": concurrency,
               "strict": strict, "letter_only": letter_only, "cancel": cancel, "retained": retained, "cancelled": False}
        return run, job

    def enqueue_group(self, jobs):
        """整组检查剩余容量，防止并发提交时只排入部分轮次。"""
        with self._lock:
            if len(self._jobs) + len(jobs) > self.max_queue:
                raise RunBusy("剩余队列容量不足，请减少轮数或稍后再试")
            return [self.enqueue(run, job) for run, job in jobs]

    def enqueue(self, run, job):
        run_id = run["run_id"]
        with self._lock:
            if run.get("retry_failed") and any(
                    active.get("retry_source") == run["replay_run_id"] for active in self._jobs.values()):
                raise RunBusy("该任务正在补测，请勿重复提交")
            if len(self._jobs) >= self.max_queue:
                raise RunBusy(f"任务队列已满（最多 {self.max_queue} 个），请等待或先取消")
            self.store.create_run(run)
            if run.get("retry_failed"):
                job["retry_source"] = run["replay_run_id"]
            self._jobs[run_id] = job
            self._queue.append(job)
            self._ensure_worker()
        logger.info("创建任务 %s model=%s subject=%s sample=%d", run_id, run["model_id"], run["subject"], run["total"])
        reused = len(job["retained"])
        return {"run_id": run_id, "status": "pending", "seed": run["seed"],
                "reused": reused, "remaining": run["total"] - reused,
                "total": run["total"], "created_at": run["created_at"]}

    # ---------- 队列 ----------
    def _ensure_worker(self):
        """调用方需持有 self._lock。空闲时线程退出，有新任务再拉起。"""
        if self._worker and self._worker.is_alive():
            return
        self._worker = threading.Thread(target=self._loop, name="benchmark-worker", daemon=True)
        self._worker.start()

    def _loop(self):
        while True:
            with self._lock:
                job = self._queue.popleft() if self._queue else None
                if job is None:
                    if self._worker is threading.current_thread():
                        self._worker = None
                    return
                if job["cancelled"]:
                    continue
                self._running_id = job["run_id"]
                self._cancel = job["cancel"]
            try:
                self._execute(job)
            finally:
                with self._lock:
                    self._jobs.pop(job["run_id"], None)
                    if self._running_id == job["run_id"]:
                        self._running_id = self._cancel = None

    def position(self, run_id: str):
        """排队中返回队列位置（1 起），执行中返回 0，否则 None。"""
        with self._lock:
            if run_id == self._running_id:
                return 0
            for index, job in enumerate(self._queue, 1):
                if job["run_id"] == run_id:
                    return index
        return None

    def queued_count(self) -> int:
        with self._lock:
            return len(self._queue)

    def status(self) -> dict:
        """调度器状态：正在执行的任务、排队数量、队列上限。"""
        with self._lock:
            return {"running_run_id": self._running_id, "queued": len(self._queue),
                    "available_slots": max(0, self.max_queue - len(self._jobs)),
                    "max_queue": self.max_queue}

    # ---------- 执行 ----------
    def _execute(self, job):
        run_id, questions, client = job["run_id"], job["questions"], job["client"]
        cancel, retained, strict = job["cancel"], job["retained"], job["strict"]
        status, error_msg = "failed", ""
        try:
            with self._lock:
                if not cancel.is_set():
                    self.store.update_run(run_id, status="running", started_at=now())
            logger.info("任务 %s 开始执行，共 %d 题", run_id, len(questions))

            def progress(done, total, r):
                self.store.add_item(run_id, r)

            for question in questions:
                if cancel.is_set():
                    break
                if question.id in retained:
                    self.store.add_item(run_id, retained[question.id])
            remaining = [question for question in questions if question.id not in retained]
            executed = run_eval(client, remaining, concurrency=job["concurrency"],
                                progress=progress, should_stop=cancel.is_set, strict=strict, letter_only=job["letter_only"])
            # 只看本次实际执行的题：补测时沿用结果的题不算
            failures = [item for item in executed if item["error_type"] == "api_error"]
            if executed and len(failures) == len(executed):
                error_msg = f"本次执行的 {len(executed)} 题模型请求全部失败，请检查模型配置和服务日志"
            else:
                status = "succeeded"
                if failures:
                    error_msg = f"{len(failures)} 题模型请求失败，可用补测重试"
        except Exception:
            logger.exception("任务 %s 执行失败", run_id)
            error_msg = "评测执行失败，请查看服务日志"
        finally:
            with self._lock:
                if cancel.is_set():
                    status, error_msg = "cancelled", ""
                job["finishing"] = True
            finished_at = now()
            delay = 1
            while True:
                try:
                    self.store.update_run(run_id, status=status, error_msg=error_msg, finished_at=finished_at)
                    break
                except Exception:
                    logger.exception("任务 %s 保存结束状态失败，%s 秒后重试", run_id, delay)
                    time.sleep(delay)
                    delay = min(delay * 2, 30)
            logger.info("任务 %s 结束 status=%s", run_id, status)

    # ---------- 取消 ----------
    def cancel(self, run_id: str) -> str:
        with self._lock:
            job = self._jobs.get(run_id)
            if job is None:
                if not self.store.get_run(run_id):
                    raise KeyError(run_id)
                raise ValueError("任务已结束，无法取消")
            if run_id == self._running_id:
                if job["cancel"].is_set():
                    raise ValueError("任务已在取消中")
                if job.get("finishing"):
                    raise ValueError("评测已结束，正在保存状态")
                self.store.update_run(run_id, status="cancelling")
                job["cancel"].set()
                logger.warning("任务 %s 被取消（执行中）", run_id)
                return "cancelling"
            job["cancelled"] = True
            try:
                self._queue.remove(job)
            except ValueError:
                pass
            self._jobs.pop(run_id, None)
            self.store.update_run(run_id, status="cancelled", finished_at=now())
        logger.warning("任务 %s 被取消（排队中）", run_id)
        return "cancelled"

    # ---------- 查询 ----------
    def report(self, run_id: str) -> dict:
        snapshot = self.store.get_snapshot(run_id)
        if not snapshot:
            raise KeyError(run_id)
        return self._summarize(run_id, snapshot)

    @staticmethod
    def _summarize(run_id, snapshot):
        run, items = snapshot["run"], snapshot["items"]
        run = dict(run)
        # 以逐题结果为准重算计数（本地与 PG 两种存储的计数器口径由此统一）
        overall = stats.overall(items, run)
        is_final = run["status"] in FINAL_STATUSES
        total, done, api_error = overall["total"], overall["done"], overall["api_error"]
        max_truncated = max_truncated_rate()
        min_valid = _rate_setting("BENCHMARK_MIN_VALID_RATE", 0.0)
        if run.get("experiment"):
            comparison_reason = "experiment"
        elif not run.get("benchmark"):
            comparison_reason = "not_benchmark"
        elif not is_final or done != total:
            comparison_reason = "incomplete"
        elif api_error:
            comparison_reason = "api_errors"
        elif run.get("_question_ids") and (
                len(set(run["_question_ids"])) != total or
                set(run["_question_ids"]) != {r["question_id"] for r in items}):
            comparison_reason = "question_mismatch"
        elif total and overall["truncated"] / total > max_truncated:
            comparison_reason = "truncated"
        elif not overall["scored"]:
            comparison_reason = "no_valid_answers"
        elif overall["scored"] / total < min_valid:
            comparison_reason = "low_valid_rate"
        elif run["status"] != "succeeded":
            comparison_reason = "not_succeeded"
        else:
            comparison_reason = None

        return {
            "run_id": run_id,
            "model_id": run.get("model_id"),
            "model_name": run.get("model_name"),
            "model_version": run.get("model_version"),
            "deployment": run.get("deployment", {}),
            "dataset": run.get("dataset"),
            "task1_group": run.get("task1_group"),
            "parameters_b": run.get("parameters_b"),
            "retry_failed": bool(run.get("retry_failed")),
            "model_parameters": run.get("model_parameters", {}),
            "is_final": is_final,
            "evaluation_scope": run.get("evaluation_scope", EVALUATION_SCOPE),
            "grading_version": run.get("grading_version"),
            "option_order": run.get("option_order", "original"),
            "protocol": {key: run.get(key) for key in
                         ("grading_version", "prompt_version", "strict", "letter_only", "temperature", "max_tokens",
                          "effective_thinking", "option_order", "concurrency", "seed", "model_version")},
            "comparison": {
                "eligible": comparison_reason is None,
                "reason": comparison_reason,
                "score": round(overall["correct"] / total, 4) if comparison_reason is None and total else None,
                "paper_id": run.get("paper_id"),
                "protocol_id": run.get("protocol_id"),
                "max_truncated_rate": max_truncated,
                "min_valid_rate": min_valid,
                "warnings": ["invalid_answers"] if overall["invalid"] else [],
                "can_retry": bool(run.get("protocol_id") and is_final and (api_error or done < total)),
            },
            "overall": overall,
            "by_difficulty": stats.group_rates(items, "difficulty"),
            "by_knowledge": stats.group_rates(items, "knowledge"),
            "by_option_count": stats.by_option_count(items),
            "dimensions": {"difficulty": any(r.get("difficulty") for r in items),
                           "knowledge": any(r.get("knowledge") for r in items)},
        }

    def compare(self, run_ids: list[str]) -> dict:
        if len(run_ids) < 2 or len(set(run_ids)) != len(run_ids):
            raise ValueError("正式对比至少需要两个不同的任务 ID")
        reference = None
        answers, questions = {}, {}
        rows = []
        for run_id in run_ids:
            snapshot = self.store.get_snapshot(run_id)
            if not snapshot:
                raise KeyError(run_id)
            report = self._summarize(run_id, snapshot)
            comparison = report["comparison"]
            if reference is None:
                reference = comparison
                whole_paper_pairs = bool(report["protocol"].get("letter_only"))
                questions = {r["question_id"]: (r.get("stem"), r.get("options"), r.get("gold"))
                             for r in snapshot["items"]}
            if (comparison["paper_id"], comparison["protocol_id"]) != (
                reference["paper_id"], reference["protocol_id"]
            ):
                raise ValueError("正式对比要求相同的题集和评测设置")
            if not comparison["eligible"]:
                reason = {"incomplete": "尚未完成", "api_errors": "存在接口错误，请先补测",
                          "truncated": f"截断率超过 {comparison['max_truncated_rate']:.0%}，请调大 max_tokens 后重跑",
                          "question_mismatch": "逐题结果与冻结题号不符",
                          "no_valid_answers": "没有有效作答，请检查服务响应和输出格式",
                          "low_valid_rate": f"有效输出率低于 {comparison['min_valid_rate']:.1%}",
                          "experiment": "实验轮次请使用实验报告",
                          "not_succeeded": "未成功结束", "not_benchmark": "不是正式评测"}.get(comparison["reason"])
                raise ValueError(f"任务 {run_id} 尚不符合正式对比条件（{reason}）")
            overall = report["overall"]
            answers[run_id] = {r["question_id"]: (r.get("pred"), r["is_correct"], r.get("error_type"))
                               for r in snapshot["items"]}
            dataset = report.get("dataset") or {}
            deployment = report.get("deployment") or {}
            rows.append({
                "run_id": run_id,
                "model_id": report["model_id"],
                "baseline": report["model_id"] in registry.BASELINE_IDS,
                "model_name": report["model_name"],
                "model_version": report["model_version"],
                "score": comparison["score"],
                "valid_accuracy": overall["valid_accuracy"],
                "scored": overall["scored"],
                "latency_sum_ms": overall["latency_sum_ms"],
                "latency_count": overall["latency_count"],
                "ci95": stats.wilson(overall["correct"], overall["total"]),
                "task1_group": report["task1_group"], "parameters_b": report["parameters_b"],
                "dataset_subject": dataset.get("subject"), "eligible_at_freeze": dataset.get("eligible"),
                "dataset_version": dataset.get("version"),
                "dataset_mode": dataset.get("mode"), "paper_id": comparison["paper_id"],
                "protocol_id": comparison["protocol_id"], "retry_failed": report["retry_failed"],
                "deployment_kind": deployment.get("kind"), "hardware": deployment.get("hardware"),
                "quantization": deployment.get("quantization"),
                "correct": overall["correct"],
                "total": overall["total"],
                "valid_response_rate": overall["valid_response_rate"],
                "invalid": overall["invalid"],
                "truncated": overall["truncated"],
                "truncated_rate": overall["truncated_rate"],
                "avg_latency_ms": overall["avg_latency_ms"],
                "p50_latency_ms": overall["p50_latency_ms"],
                "timeout_rate": overall["timeout_rate"],
                "elapsed_seconds": overall["elapsed_seconds"],
                "p95_latency_ms": overall["p95_latency_ms"],
                "tokens_in": overall["tokens_in"],
                "tokens_out": overall["tokens_out"],
                "cost_cny": overall["cost_cny"],
            })
        rows.sort(key=lambda row: (-row["correct"], row["run_id"]))
        for index, row in enumerate(rows):
            row["rank"] = (rows[index - 1]["rank"] if index and row["correct"] == rows[index - 1]["correct"]
                           else index + 1)

        verdicts = {rid: {qid: correct is True for qid, (_, correct, _) in items.items()
                          if whole_paper_pairs or correct is not None} for rid, items in answers.items()}
        pairwise = []
        for i, a in enumerate(run_ids):
            for b in run_ids[i + 1:]:
                common = [qid for qid in verdicts[a] if qid in verdicts[b]]
                a_win = sum(1 for qid in common if verdicts[a][qid] and not verdicts[b][qid])
                b_win = sum(1 for qid in common if verdicts[b][qid] and not verdicts[a][qid])
                p_value = stats.mcnemar(a_win, b_win)
                pairwise.append({"run_id_a": a, "run_id_b": b, "n_common": len(common),
                                 "a_only_correct": a_win, "b_only_correct": b_win,
                                 "p_value": p_value, "significant": p_value < 0.05})
        note = None
        if pairwise and not any(p["significant"] for p in pairwise):
            note = "各模型差异未达到统计显著（p ≥ 0.05），排名仅供参考，不宜下结论"
        differing, common_wrong, mixed = [], [], []
        for qid in sorted(questions):
            responses = [answers[rid].get(qid) for rid in run_ids]
            if None in responses:
                raise ValueError("同卷任务的逐题结果未对齐")
            if len(set(responses)) > 1:
                differing.append(qid)
            if all(correct is False and not err for _, correct, err in responses):
                common_wrong.append(qid)
            if len({correct is True for _, correct, _ in responses}) > 1:
                mixed.append(qid)

        def example(qid):
            stem, options, gold = questions[qid]
            return {"question_id": qid, "stem": stem, "options": options, "gold": gold,
                    "answers": [{"run_id": rid, "pred": answers[rid][qid][0],
                                 "is_correct": answers[rid][qid][1], "error_type": answers[rid][qid][2]}
                                for rid in run_ids]}
        return {"paper_id": reference["paper_id"], "protocol_id": reference["protocol_id"],
                "results": rows, "pairwise": pairwise, "note": note,
                "pairwise_basis": "whole_paper" if whole_paper_pairs else "mutually_scored",
                "mixed_correctness_count": len(mixed),
                "common_wrong_count": len(common_wrong), "common_wrong_examples": [example(q) for q in common_wrong[:5]],
                "disagreement_count": len(differing), "disagreement_examples": [example(q) for q in differing[:5]]}

    def _ordered_items(self, run_id: str) -> list:
        """按题目在试卷里的顺序排列逐题结果（并发下完成顺序是乱的）。"""
        snapshot = self.store.get_snapshot(run_id)
        if not snapshot:
            raise KeyError(run_id)
        order = {qid: index for index, qid in enumerate(snapshot["run"].get("_question_ids") or [])}
        items = snapshot["items"]
        return sorted(items, key=lambda r: order.get(r["question_id"], len(order)))

    def _filtered_items(self, run_id, filter):
        if filter not in ITEM_FILTERS:
            raise ValueError(f"filter 必须是 {'/'.join(ITEM_FILTERS)}")
        all_items = self._ordered_items(run_id)
        if filter == "wrong":
            all_items = [r for r in all_items if r["is_correct"] is False]
        elif filter == "invalid":
            all_items = [r for r in all_items if r.get("error_type") in ("empty", "invalid_format")]
        elif filter == "api_error":
            all_items = [r for r in all_items if r.get("error_type") == "api_error"]
        elif filter == "truncated":
            all_items = [r for r in all_items if r.get("error_msg") == TRUNCATED_OUTPUT]
        return all_items

    def items(self, run_id: str, page: int = 1, size: int = 20, only_wrong: bool = False,
              filter: str = "all"):
        filter = "wrong" if only_wrong else filter
        all_items = self._filtered_items(run_id, filter)
        total = len(all_items)
        start = max(page - 1, 0) * size
        rows = []
        for r in all_items[start:start + size]:
            rows.append({
                "question_id": r["question_id"],
                "qtype": r.get("qtype", ""),
                "stem": r.get("stem", ""),
                "options": r.get("options", {}),
                "images": r.get("images", []),
                "gold": r.get("gold", ""),
                "pred": r.get("pred", ""),
                "is_correct": r.get("is_correct"),
                "error_type": r.get("error_type", ""),
                "error_msg": r.get("error_msg", ""),
                "output_truncated": r.get("error_msg") == TRUNCATED_OUTPUT,
                "parse_rule": r.get("parse_rule", ""),
                "raw_output": r.get("raw_output", ""),
                "knowledge": r.get("knowledge", []),
                "difficulty": r.get("difficulty", ""),
                "latency_ms": r.get("latency_ms", 0),
                "tokens_in": r.get("tokens_in", 0),
                "tokens_out": r.get("tokens_out", 0),
            })
        return {"total": total, "page": page, "size": size, "filter": filter, "items": rows}

    # ---------- 导出 ----------
    def export_audit(self, run_id):
        snapshot = self.store.get_snapshot(run_id)
        if not snapshot:
            raise KeyError(run_id)
        report = self._summarize(run_id, snapshot)
        run = snapshot["run"]
        record = {k: run.get(k) for k in ("run_id", "model_id", "subject_code", "status", "created_at",
                  "started_at", "finished_at", "benchmark", "replay_run_id", "retry_failed", "dataset")}
        record.update({key: report[key] for key in ("protocol", "comparison", "overall")})
        return json.dumps(record, ensure_ascii=False, indent=2), "application/json", f"audit_{run_id}.json"

    def export_items(self, run_id: str, fmt: str = "csv", filter: str = "all") -> tuple:
        """逐题明细导出，返回 (内容, media_type, 文件名)。"""
        if fmt not in ("csv", "jsonl"):
            raise ValueError("fmt 必须是 csv 或 jsonl")
        items = self._filtered_items(run_id, filter)
        stamp = run_id.removeprefix("r_") + (f"_{filter}" if filter != "all" else "")
        if fmt == "jsonl":
            body = "".join(json.dumps(
                {key: r.get(key, "") for key in EXPORT_COLUMNS if key != "options"} | {
                    "options": r.get("options", {}), "output_truncated": r.get("error_msg") == TRUNCATED_OUTPUT,
                    "parse_rule": r.get("parse_rule", ""), "is_correct": r.get("is_correct")},
                ensure_ascii=False) + "\n" for r in items)
            return body, "application/x-ndjson", f"run_{stamp}.jsonl"
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=EXPORT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for r in items:
            row = dict(r)
            options = r.get("options") or {}
            row["options"] = " | ".join(f"{key}. {options[key]}" for key in sorted(options))
            row["output_truncated"] = "true" if r.get("error_msg") == TRUNCATED_OUTPUT else "false"
            row["is_correct"] = "" if r.get("is_correct") is None else ("true" if r["is_correct"] else "false")
            row["parse_rule"] = r.get("parse_rule", "")
            for key in EXPORT_COLUMNS:
                row.setdefault(key, "")
            writer.writerow(row)
        return buffer.getvalue(), "text/csv; charset=utf-8", f"run_{stamp}.csv"

    def export_comparison(self, run_ids: list[str]) -> tuple:
        """对比表导出为 CSV，可直接进 Excel 画图。"""
        comparison = self.compare(run_ids)
        buffer = io.StringIO()
        columns = ["rank", "model_name", "model_id", "model_version", "score", "ci95_low", "ci95_high",
                   "correct", "total", "valid_response_rate", "invalid", "truncated", "truncated_rate",
                   "avg_latency_ms", "p50_latency_ms", "p95_latency_ms", "timeout_rate", "elapsed_seconds",
                   "tokens_in", "tokens_out", "cost_cny", "run_id", "task1_group", "parameters_b",
                   "dataset_subject", "dataset_version", "eligible_at_freeze", "dataset_mode", "paper_id", "protocol_id",
                   "deployment_kind", "hardware", "quantization", "retry_failed", "baseline", "valid_accuracy"]
        writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in comparison["results"]:
            ci = row.get("ci95") or [None, None]
            writer.writerow({**row, "ci95_low": ci[0], "ci95_high": ci[1]})
        return buffer.getvalue(), "text/csv; charset=utf-8", f"comparison_{comparison['paper_id'][:12]}.csv"

    # ---------- 离线重判 ----------
    def regrade(self, run_id: str) -> dict:
        """用当前判分规则重新解析已存的模型原始输出，只出差异表，不改原任务。

        用途：判分规则升级后，量化"旧口径 vs 新口径"差了多少题。
        """
        snapshot = self.store.get_snapshot(run_id)
        if not snapshot:
            raise KeyError(run_id)
        run, items = snapshot["run"], snapshot["items"]
        strict = bool(run.get("strict"))
        changes, regraded = [], []
        mixed_questions = {q["id"]: Question(**q) for q in run.get("_questions", [])
                           if q.get("qtype") in ("填空题", "多选题")}
        for item in items:
            new = dict(item)
            if item.get("error_type") == "api_error":
                regraded.append(new)
                continue
            question = mixed_questions.get(item["question_id"])
            raw = item.get("raw_output") or ""
            if item.get("error_msg") == TRUNCATED_OUTPUT:
                pred, rule, err = "", "", item.get("error_type") or "invalid_format"
            elif question:
                pred, err, rule = mixed.parse(question, raw, strict)
            else:
                pred, err, rule = parse_answer_detail(raw, strict=strict, letter_only=run.get("letter_only", False))
                if err == "invalid_format" and not strict:
                    pred = _letter_text_fallback(raw, item.get("options") or {}) or ""
                    rule = "letter_text" if pred else ""
                err = "" if pred else err
                if pred and pred not in (item.get("options") or {}):
                    pred, err = "", "invalid_format"
            new_pred = pred
            new_correct = mixed.matches(question, pred) if question else None if not new_pred else new_pred == item.get("gold")
            if (new_pred, new_correct) != (item.get("pred"), item.get("is_correct")):
                changes.append({"question_id": item["question_id"], "gold": item.get("gold"),
                                "old_pred": item.get("pred"), "old_is_correct": item.get("is_correct"),
                                "new_pred": new_pred, "new_is_correct": new_correct, "rule": rule})
            new.update(pred=new_pred, is_correct=new_correct, error_type=err)
            regraded.append(new)
        counters = {key: value for key, value in run.items()
                    if key not in ("invalid", "api_error", "tokens_in", "tokens_out")}
        return {"run_id": run_id,
                "grading_version_run": run.get("grading_version"),
                "grading_version_current": "mixed-v1" if mixed_questions else GRADING_VERSION,
                "strict": strict, "changed": len(changes), "changes": changes,
                "before": stats.overall(items, run), "after": stats.overall(regraded, counters)}

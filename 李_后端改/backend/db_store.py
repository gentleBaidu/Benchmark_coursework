# -*- coding: utf-8 -*-
"""PostgreSQL 任务存储，使用 public.models / eval_runs / eval_results。

性能约定：
- 进度查询 / 列表 / 写入计数不读取 params._questions（整份题目快照），只有取快照时才读；
- add_item 用一条原子 UPDATE 累加计数器，不再先 SELECT ... FOR UPDATE 整行；
- 连接由 db_repo.connection() 复用。
"""
from contextlib import contextmanager

from psycopg.types.json import Jsonb

from backend import db_repo
from backend.models import SUBJECT_CN
from backend.store import public_run
from backend.store_base import RunStore


_RUN_COLUMNS = {
    "done": "progress_done", "correct": "correct_count", "invalid": "invalid_count",
    "api_error": "api_error_count", "tokens_in": "total_tokens_in",
    "tokens_out": "total_tokens_out", "accuracy": "accuracy",
    "avg_latency_ms": "avg_latency_ms", "error_msg": "error_msg",
    "started_at": "started_at", "finished_at": "finished_at", "status": "status",
}
_RUN_COLUMNS_SQL = ", ".join(f"r.{column} AS {key}" for key, column in _RUN_COLUMNS.items())
_BASE_SELECT = f"""
    SELECT r.id, r.model_id, r.subject, r.sample_size, r.question_ids, r.prompt_version,
           r.progress_total, r.created_at, {_RUN_COLUMNS_SQL},
           m.code AS model_code, m.name AS model_display_name
"""
_SELECT_RUN = _BASE_SELECT + ", r.params - '_questions' AS params\n    FROM public.eval_runs r JOIN public.models m ON m.id = r.model_id\n"
_SELECT_RUN_FULL = _BASE_SELECT + ", r.params AS params\n    FROM public.eval_runs r JOIN public.models m ON m.id = r.model_id\n"


def _decode_run(row):
    if row is None:
        return None
    run = {
        **(row["params"] or {}),
        "run_id": row["id"],
        "model_id": row["model_code"],
        "subject": SUBJECT_CN.get(row["subject"], row["subject"]),
        "subject_code": row["subject"],
        "difficulty": "",
        "sample_size": row["sample_size"],
        "total": row["progress_total"],
        "prompt_version": row["prompt_version"],
        "_question_ids": row["question_ids"],
        **{key: row[key] for key in _RUN_COLUMNS},
    }
    run.setdefault("model_name", row["model_display_name"])
    if run["status"] == "running" and run.get("_cancelling"):
        run["status"] = "cancelling"
    for field in ("created_at", "started_at", "finished_at"):
        stamp = row[field]
        run[field] = stamp.isoformat() if stamp else None
    if run["accuracy"] is not None:
        run["accuracy"] = float(run["accuracy"])
    for field in ("tokens_in", "tokens_out"):
        run[field] = run[field] or 0
    run["error_msg"] = run["error_msg"] or ""
    return run


class DbRunStore(RunStore):
    @contextmanager
    def _transaction(self, *, read_only=True, consistent=False):
        with db_repo.connection(read_only=read_only) as conn:
            if consistent:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            yield conn

    def create_run(self, run: dict):
        metadata_keys = (
            "model_name", "model_version", "thinking", "effective_thinking", "temperature",
            "max_tokens", "strict", "letter_only", "replay_run_id", "retry_failed", "benchmark", "paper_id",
            "protocol_id", "grading_version", "evaluation_scope", "option_order", "seed",
            "concurrency", "price_per_1m", "deployment", "model_parameters", "dataset", "task1_group",
            "parameters_b", "experiment", "_model_endpoint_id", "_questions",
        )
        params = {key: run[key] for key in metadata_keys if key in run}
        params["_managed_by_backend"] = True
        with self._transaction(read_only=False) as conn:
            conn.execute("""
                INSERT INTO public.models (code, name, provider, api_base, model_name, is_local)
                SELECT %s, %s, %s, %s, %s, %s
                WHERE NOT EXISTS (SELECT 1 FROM public.models WHERE code = %s)
                ON CONFLICT (code) DO NOTHING
                """, (run["model_id"], run["model_name"], run["_provider"], run["_api_base"],
                      run["model_version"], run["_provider"] in ("mock", "local", "ollama", "vllm", "llamacpp"),
                      run["model_id"]))
            conn.execute("""
                INSERT INTO public.eval_runs
                    (id, model_id, subject, sample_size, question_ids, prompt_version,
                     params, status, progress_total, created_at)
                VALUES (%s, (SELECT id FROM public.models WHERE code = %s), %s, %s,
                        %s, %s, %s, 'pending', %s, %s)
                """, (run["run_id"], run["model_id"], run["subject_code"], run["sample_size"],
                      run["_question_ids"], run["prompt_version"],
                      Jsonb(params), run["total"], run["created_at"]))

    def _select_run(self, conn, run_id, *, with_questions=False):
        sql = _SELECT_RUN_FULL if with_questions else _SELECT_RUN
        return conn.execute(sql + " WHERE r.id = %s", (run_id,)).fetchone()

    def get_run(self, run_id: str):
        with self._transaction() as conn:
            return _decode_run(self._select_run(conn, run_id))

    def get_paper_run(self, run_id: str):
        with self._transaction() as conn:
            return _decode_run(self._select_run(conn, run_id, with_questions=True))

    def _update(self, conn, run_id, fields):
        values = dict(fields)
        params = {key: values.pop(key) for key in tuple(values) if key.startswith("_")}
        if "status" in values:
            params["_cancelling"] = values["status"] == "cancelling"
            if params["_cancelling"]:
                values["status"] = "running"
        if "error_msg" in values:
            values["error_msg"] = values["error_msg"] or None
        updates = [f"{_RUN_COLUMNS[key]} = %s" for key in values]
        args = list(values.values())
        if params:
            updates.append("params = params || %s")
            args.append(Jsonb(params))
        if updates:
            conn.execute(
                f"UPDATE public.eval_runs SET {', '.join(updates)} WHERE id = %s",
                (*args, run_id),
            )

    def update_run(self, run_id: str, **fields):
        with self._transaction(read_only=False) as conn:
            self._update(conn, run_id, fields)

    def add_item(self, run_id: str, item: dict):
        error = item["error_type"]
        scored = error not in ("empty", "invalid_format", "api_error")
        is_correct = (item["is_correct"] is True) if scored else None
        correct_inc = 1 if is_correct else 0
        invalid_inc = 1 if error in ("empty", "invalid_format") else 0
        api_error_inc = 1 if error == "api_error" else 0
        with self._transaction(read_only=False) as conn:
            cursor = conn.execute("""
                INSERT INTO public.eval_results
                    (run_id, question_id, prompt_text, raw_output, parsed_answer,
                     is_correct, error_type, error_msg, latency_ms, tokens_in, tokens_out)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id, question_id) DO NOTHING
                """, (run_id, item["question_id"], item.get("prompt", ""), item.get("raw_output", ""),
                      [item["pred"]] if item["pred"] else None, is_correct,
                      error, item.get("error_msg") or None, item.get("latency_ms"),
                      item.get("tokens_in") or 0, item.get("tokens_out") or 0))
            if cursor.rowcount:
                # 一条语句原子累加：progress_done 等右侧的值是更新前的旧值
                conn.execute("""
                    UPDATE public.eval_runs SET
                        progress_done = progress_done + 1,
                        correct_count = correct_count + %(correct)s,
                        invalid_count = invalid_count + %(invalid)s,
                        api_error_count = api_error_count + %(api_error)s,
                        total_tokens_in = total_tokens_in + %(tokens_in)s,
                        total_tokens_out = total_tokens_out + %(tokens_out)s,
                        avg_latency_ms = (COALESCE(avg_latency_ms, 0) * progress_done + %(latency)s)
                                         / (progress_done + 1),
                        accuracy = CASE
                            WHEN progress_total > 0
                            THEN (correct_count + %(correct)s)::numeric / progress_total
                            ELSE NULL END
                    WHERE id = %(run_id)s
                """, {"correct": correct_inc, "invalid": invalid_inc, "api_error": api_error_inc,
                      "tokens_in": int(item.get("tokens_in") or 0),
                      "tokens_out": int(item.get("tokens_out") or 0),
                      "latency": int(item.get("latency_ms") or 0), "run_id": run_id})

    def get_snapshot(self, run_id: str) -> dict | None:
        with self._transaction(consistent=True) as conn:
            run = _decode_run(self._select_run(conn, run_id, with_questions=True))
            if run is None:
                return None
            rows = conn.execute("""
                SELECT question_id, parsed_answer AS pred, prompt_text AS prompt, is_correct,
                       error_type, error_msg, raw_output, latency_ms, tokens_in, tokens_out
                FROM public.eval_results WHERE run_id = %s ORDER BY id
                """, (run_id,)).fetchall()
        questions = {q["id"]: q for q in run.get("_questions", [])}
        items = []
        for row in rows:
            question = questions.get(row["question_id"], {})
            row["pred"] = ",".join(row["pred"] or [])
            if row["error_type"]:
                row["is_correct"] = None
            row["raw_output"] = row["raw_output"] or ""
            row["parse_rule"] = ""
            items.append({**question, **row, "gold": question.get("answer", "")})
        return {"run": run, "items": items}

    def get_items(self, run_id: str) -> list:
        snapshot = self.get_snapshot(run_id)
        return snapshot["items"] if snapshot else []

    def list_runs(self, page: int = 1, size: int = 10, status: str = ""):
        actual = """CASE WHEN r.status = 'running' AND r.params->>'_cancelling' = 'true'
                    THEN 'cancelling' ELSE r.status END"""
        where = f" WHERE {actual} = %s" if status else ""
        params = (status,) if status else ()
        with self._transaction(consistent=True) as conn:
            total = conn.execute(
                "SELECT count(*) AS total FROM public.eval_runs r" + where, params
            ).fetchone()["total"]
            rows = conn.execute(
                _SELECT_RUN + where + " ORDER BY r.created_at DESC, r.id DESC LIMIT %s OFFSET %s",
                (*params, size, (page - 1) * size),
            )
            return total, [public_run(_decode_run(row)) for row in rows]

    def fail_stale(self, reason: str = "服务重启，任务中断", *, interrupted=None) -> int:
        with self._transaction(read_only=False) as conn:
            rows = conn.execute("""
                UPDATE public.eval_runs SET status = 'failed', error_msg = %s, finished_at = now()
                WHERE status IN ('pending', 'running')
                  AND params->>'_managed_by_backend' = 'true'
                RETURNING id, params->>'_cancelling' AS cancelling
                """, (reason,)).fetchall()
        if interrupted is not None:
            interrupted.extend(sorted(row["id"] for row in rows if row["cancelling"] != "true"))
        return len(rows)

    def health(self) -> dict:
        try:
            db_repo.ping()
            return {"status": "ok", "mode": "postgres", "detail": db_repo.DB_DEFAULTS["dbname"]}
        except Exception as e:
            return {"status": "error", "mode": "postgres", "detail": str(e)[:200]}

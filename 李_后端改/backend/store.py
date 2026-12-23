# -*- coding: utf-8 -*-
"""任务与逐题结果的本地存储。

布局（目录 数据/任务/）：
  {run_id}.json           任务元数据 + 计数器（小文件，轮询只读它）
  {run_id}.items.jsonl    逐题结果，一题一行，追加写
  {run_id}.paper          不随进度更新的题目和题号快照

旧格式（items 内嵌在 {run_id}.json 里）仍可读；下次写入时自动迁移。
"""
import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone

from backend import PROJECT_DIR
from backend.store_base import RunStore

_TZ = timezone(timedelta(hours=8))
RUNS_DIR = os.path.join(PROJECT_DIR, "数据", "任务")
_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


class LocalRunStore(RunStore):
    def __init__(self, directory: str = RUNS_DIR):
        self.dir = directory
        os.makedirs(self.dir, exist_ok=True)
        self._lock = threading.RLock()

    # ---------- 内部读写 ----------
    @staticmethod
    def _valid(run_id: str) -> bool:
        return bool(run_id) and bool(_ID_PATTERN.fullmatch(run_id))

    def _path(self, run_id: str) -> str:
        if not self._valid(run_id):
            raise ValueError("无效的任务 ID")
        return os.path.join(self.dir, f"{run_id}.json")

    def _items_path(self, run_id: str) -> str:
        return os.path.join(self.dir, f"{run_id}.items.jsonl")

    def _paper_path(self, run_id):
        return os.path.splitext(self._path(run_id))[0] + ".paper"

    def _read_meta(self, run_id: str) -> dict | None:
        """只读任务元数据（不碰逐题结果），供轮询、列表使用。"""
        if not self._valid(run_id):
            return None
        path = self._path(run_id)
        try:
            with open(path, encoding="utf-8") as f:
                obj = json.load(f)
        except FileNotFoundError:
            return None
        except json.JSONDecodeError:
            return None
        return obj if isinstance(obj, dict) and isinstance(obj.get("run"), dict) else None

    def _read_items(self, run_id: str, obj: dict) -> list:
        items = list(obj.get("items") or [])
        path = self._items_path(run_id)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            items.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue    # 写到一半断电留下的残行，跳过
        return items

    def _with_paper(self, run):
        if run.pop("_paper_file", False) and "_questions" not in run:
            with open(self._paper_path(run["run_id"]), encoding="utf-8") as f:
                paper = json.load(f)
            run["_questions"] = paper["_questions"]
            if "_question_ids" in paper:
                run["_question_ids"] = paper["_question_ids"]
        return run

    def _load(self, run_id: str):
        obj = self._read_meta(run_id)
        if obj is None:
            return None
        return {"run": self._with_paper(obj["run"]), "items": self._read_items(run_id, obj)}

    def _migrate(self, run_id: str, obj: dict):
        """旧格式：把内嵌 items 搬到 jsonl，之后元数据文件不再带 items。"""
        if not obj.get("items"):
            return
        path = self._items_path(run_id)
        existing = 0
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                existing = sum(1 for line in f if line.strip())
        with open(path, "a", encoding="utf-8") as f:
            for item in obj["items"][existing:]:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        obj.pop("items", None)

    def _save(self, obj: dict):
        run_id = obj["run"]["run_id"]
        self._migrate(run_id, obj)
        self._write_json(self._path(run_id), obj)

    @staticmethod
    def _write_json(path, obj):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)   # 原子替换，轮询时不会读到半个文件

    def _append_item(self, run_id: str, item: dict):
        with open(self._items_path(run_id), "a", encoding="utf-8") as f:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")

    # ---------- 任务 ----------
    def create_run(self, run: dict):
        with self._lock:
            meta = dict(run)
            path = self._path(run["run_id"])
            if os.path.exists(path):
                raise ValueError("任务 ID 重复")
            if "_questions" in meta:
                paper = {key: meta.pop(key) for key in ("_questions", "_question_ids") if key in meta}
                self._write_json(self._paper_path(run["run_id"]), paper)
                meta["_paper_file"] = True
            self._save({"run": meta})

    def get_run(self, run_id: str):
        with self._lock:
            run = self.get_summary(run_id)
            return self._with_paper(run) if run else None

    def get_summary(self, run_id: str):
        with self._lock:
            obj = self._read_meta(run_id)
            return dict(obj["run"]) if obj else None

    def update_run(self, run_id: str, **fields):
        with self._lock:
            obj = self._read_meta(run_id)
            if not obj:
                return
            obj["run"].update(fields)
            self._save(obj)

    def add_item(self, run_id: str, item: dict):
        """追加一题结果（一行），同时累加任务计数器。"""
        with self._lock:
            obj = self._read_meta(run_id)
            if not obj:
                return
            self._migrate(run_id, obj)
            self._append_item(run_id, item)
            run = obj["run"]
            run.update(item_progress(run, item))
            self._save(obj)

    def get_items(self, run_id: str) -> list:
        with self._lock:
            obj = self._read_meta(run_id)
            return self._read_items(run_id, obj) if obj else []

    def get_snapshot(self, run_id: str) -> dict | None:
        with self._lock:
            return self._load(run_id)

    def list_runs(self, page: int = 1, size: int = 10, status: str = ""):
        with self._lock:
            runs = []
            for name in os.listdir(self.dir):
                if not name.endswith(".json"):
                    continue
                obj = self._read_meta(name[:-5])
                if obj:
                    runs.append(obj["run"])
            if status:
                runs = [r for r in runs if r.get("status") == status]
            runs.sort(key=lambda r: r.get("created_at", ""), reverse=True)
            total = len(runs)
            start = max(page - 1, 0) * size
            return total, [public_run(r) for r in runs[start:start + size]]

    def delete_run(self, run_id: str) -> bool:
        with self._lock:
            if not self._read_meta(run_id):
                return False
            base = self._path(run_id)
            for path in (base, self._items_path(run_id), base + ".tmp", self._paper_path(run_id)):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
            return True

    def health(self) -> dict:
        probe = os.path.join(self.dir, ".health-probe")
        try:
            with open(probe, "w", encoding="utf-8") as f:
                f.write("ok")
            os.remove(probe)
            return {"status": "ok", "mode": "local", "detail": self.dir}
        except OSError as e:
            return {"status": "error", "mode": "local", "detail": str(e)}

    def has_running(self) -> bool:
        with self._lock:
            for name in os.listdir(self.dir):
                if not name.endswith(".json"):
                    continue
                obj = self._read_meta(name[:-5])
                if obj and obj["run"].get("status") in ("pending", "running", "cancelling"):
                    return True
            return False

    def fail_stale(self, reason: str = "服务重启，任务中断", *, interrupted=None) -> int:
        """服务启动时，把上次残留的未结束任务标记为失败。"""
        stamp = datetime.now(_TZ).isoformat(timespec="seconds")
        count = 0
        with self._lock:
            for name in sorted(os.listdir(self.dir)):
                if not name.endswith(".json"):
                    continue
                obj = self._read_meta(name[:-5])
                if not obj:
                    continue
                run = obj["run"]
                if run.get("status") in ("pending", "running", "cancelling"):
                    if interrupted is not None and run["status"] != "cancelling":
                        interrupted.append(run["run_id"])
                    # 若进程在明细追加后、计数写入前中断，按落盘明细恢复进度。
                    if run.get("_paper_file"):
                        counts = {"total": run["total"]}
                        for item in self._read_items(run["run_id"], obj):
                            counts.update(item_progress(counts, item))
                        run.update(counts)
                    run["status"] = "failed"
                    run["error_msg"] = reason
                    run["finished_at"] = stamp
                    self._save(obj)
                    count += 1
        return count


def public_run(run: dict) -> dict:
    """去掉内部字段（下划线开头）、补齐前端字段。"""
    r = {k: v for k, v in run.items() if not k.startswith("_")}
    r["total"] = run.get("total", run.get("sample_size", 0))
    r["done"] = run.get("done", 0)
    r["invalid"] = run.get("invalid", 0)
    r["api_error"] = run.get("api_error", 0)
    # 从计数重算，旧任务曾按有效作答数保存 accuracy。
    correct = r.get("correct", 0)
    scored = r["done"] - r["invalid"] - r["api_error"]
    r["accuracy"] = r["accuracy_over_total"] = round(correct / r["total"], 4) if r["total"] else None
    r["wrong"] = scored - correct
    r["unanswered"] = max(0, r["total"] - r["done"])
    r["completion_rate"] = round(r["done"] / r["total"], 4) if r["total"] else None
    r["final_accuracy"] = r["accuracy"] if r["done"] == r["total"] and r.get("status") == "succeeded" else None
    r["valid_accuracy"] = round(correct / scored, 4) if scored > 0 else None
    r["valid_over_total"] = round(scored / r["total"], 4) if r["total"] else None
    r["tokens_in"] = run.get("tokens_in", 0)
    r["tokens_out"] = run.get("tokens_out", 0)
    r["error_msg"] = run.get("error_msg", "")
    r["resumable"] = bool(run.get("protocol_id") and run.get("status") in ("failed", "cancelled")
                          and r["done"] < r["total"])
    r["can_retry"] = r["resumable"] or bool(run.get("protocol_id") and r["api_error"]
                                          and run.get("status") in ("succeeded", "failed", "cancelled"))
    return r


def item_progress(run: dict, item: dict) -> dict:
    done = run.get("done", 0) + 1
    correct = run.get("correct", 0) + (item.get("is_correct") is True)
    error = item.get("error_type")
    invalid = run.get("invalid", 0) + (error in ("empty", "invalid_format"))
    api_error = run.get("api_error", 0) + (error == "api_error")
    scored = done - invalid - api_error
    total = run.get("total", run.get("sample_size", 0))
    latency_sum = run.get("_latency_sum", 0) + int(item.get("latency_ms") or 0)
    return {
        "done": done, "correct": correct, "invalid": invalid, "api_error": api_error,
        "accuracy": round(correct / total, 4) if total else None,
        "_latency_sum": latency_sum, "_scored": scored,
        "avg_latency_ms": latency_sum // done,
        "tokens_in": run.get("tokens_in", 0) + int(item.get("tokens_in") or 0),
        "tokens_out": run.get("tokens_out", 0) + int(item.get("tokens_out") or 0),
    }

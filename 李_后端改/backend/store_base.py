# -*- coding: utf-8 -*-
"""任务存储接口。

上层（runner / api）只依赖这个接口，不关心任务存在本地 JSON 还是 PostgreSQL。
"""
from abc import ABC, abstractmethod


class RunStore(ABC):
    @abstractmethod
    def create_run(self, run: dict):
        """写入一条新任务（初始状态 pending）。"""

    @abstractmethod
    def get_run(self, run_id: str) -> dict:
        """取任务；不存在返回 None。"""

    def get_summary(self, run_id: str):
        """进度查询不需要读取完整的冻结试卷。"""
        return self.get_run(run_id)

    def get_paper_run(self, run_id: str):
        """取包含冻结试题的任务，供同卷复跑使用。"""
        return self.get_run(run_id)

    @abstractmethod
    def update_run(self, run_id: str, **fields):
        """更新任务字段（状态、进度、汇总等）。"""

    @abstractmethod
    def add_item(self, run_id: str, item: dict):
        """写入一题结果，并累加任务计数器。"""

    @abstractmethod
    def get_items(self, run_id: str) -> list:
        """取某任务的全部逐题结果。"""

    @abstractmethod
    def get_snapshot(self, run_id: str) -> dict | None:
        """同时读取任务和逐题结果，供一致的报告统计使用。"""

    @abstractmethod
    def list_runs(self, page: int = 1, size: int = 10, status: str = ""):
        """分页列出任务，返回 (总数, 当前页)。"""

    @abstractmethod
    def fail_stale(self, reason: str = "服务重启，任务中断", *, interrupted=None) -> int:
        """标记中断任务。可将本次中断且未主动取消的任务 ID 写入 interrupted。"""

    def delete_run(self, run_id: str) -> bool:
        """删除一个已结束的任务及其逐题结果；不支持删除的存储抛 NotImplementedError。"""
        raise NotImplementedError("当前存储不支持删除任务")

    def health(self) -> dict:
        """存储自检，返回 {"status": "ok"|"error", "detail": ...}。"""
        return {"status": "unknown", "detail": ""}

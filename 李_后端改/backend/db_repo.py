# -*- coding: utf-8 -*-
"""PostgreSQL 题目库读取（只读账号）+ 数据库连接管理。

连接参数从环境变量读取：
  BENCHMARK_DB_HOST       数据库主机地址
  BENCHMARK_APP_PASSWORD  组员账号 benchmark_app 的密码
也可由调用方直接传入 host / password。

连接复用：同一进程内按 (host, 只读/读写) 复用长连接（psycopg 连接可跨线程共享），
避免前端每次轮询都新建连接；连接失效时自动重建一次。
"""
import os
import sys
import threading
import time
from contextlib import contextmanager

from backend import PROJECT_DIR
from backend.models import SUBJECT_CN, Question

# 若直接 import 本模块（不经 cli），也把项目自带的第三方库目录加进来。
# 放在末尾只作兜底：虚拟环境里装好的依赖优先，避免 .pylibs 里为其他 Python 版本编译的二进制被优先加载。
_PYLIBS = os.path.join(PROJECT_DIR, ".pylibs")
if os.path.isdir(_PYLIBS) and _PYLIBS not in sys.path:
    sys.path.append(_PYLIBS)

DB_DEFAULTS = dict(port=5432, dbname="educational_llm_benchmark", user="benchmark_app")
SUBJECT_ORDER = ["history", "politics", "geography"]

_CONNECTIONS = {}
_CONNECTIONS_LOCK = threading.Lock()
_TRANSACTION_LOCKS = {True: threading.Lock(), False: threading.Lock()}
STATS_CACHE = {"expires": 0.0, "value": None}
STATS_TTL_SECONDS = 60


def _settings(host=None, password=None) -> tuple:
    host = host or os.environ.get("BENCHMARK_DB_HOST", "")
    pwd = password or os.environ.get("BENCHMARK_APP_PASSWORD", "")
    if not host or not pwd:
        from backend.env import load_env
        load_env()
        host = host or os.environ.get("BENCHMARK_DB_HOST", "")
        pwd = password or os.environ.get("BENCHMARK_APP_PASSWORD", "")
    if not host or not pwd:
        raise RuntimeError(
            "缺少数据库连接信息：请设置环境变量 BENCHMARK_DB_HOST 与 BENCHMARK_APP_PASSWORD，"
            "或填写 后端核心/.env")
    return host, pwd


def _connect(host=None, password=None, *, read_only=True):
    """新建一个连接（不缓存）。需要复用时用 connection()。"""
    import psycopg
    from psycopg.rows import dict_row

    host, pwd = _settings(host, password)
    conn = psycopg.connect(host=host, password=pwd, connect_timeout=5,
                           row_factory=dict_row, **DB_DEFAULTS)
    if read_only:
        conn.read_only = True
    return conn


def close_connections():
    """关闭缓存的长连接（测试或关停时调用）。"""
    with _CONNECTIONS_LOCK:
        for conn in _CONNECTIONS.values():
            try:
                conn.close()
            except Exception:
                pass
        _CONNECTIONS.clear()


def _cached_connection(read_only: bool):
    key = "ro" if read_only else "rw"
    with _CONNECTIONS_LOCK:
        conn = _CONNECTIONS.get(key)
        if conn is None or conn.closed:
            conn = _connect(read_only=read_only)
            _CONNECTIONS[key] = conn
        return key, conn


@contextmanager
def connection(*, read_only=True, host=None, password=None):
    """一条缓存连接同时只属于一个事务。失败时回滚，断开的连接下次重新获取。"""
    if host or password:
        with _connect(host, password, read_only=read_only) as conn:
            yield conn
        return
    with _TRANSACTION_LOCKS[read_only]:
        _, conn = _cached_connection(read_only)
        with conn.transaction():
            yield conn


def load_from_db(subject=None, limit=0, only_choice=True, skip_images=True,
                 host=None, password=None) -> list:
    """按学科取题。subject 使用 /api/subjects 返回的代码。

    - 统一题库按三种题型读取；only_choice 和 skip_images 仅用于旧表。
    - skip_images：默认跳过带图题，避免纯文本模型看不到图还计分
    """
    with connection(read_only=True, host=host, password=password) as conn:
        if UNIFIED:
            from backend.bank import load
            return load(conn, subject, limit)
        return _load_eligible(conn, subject, limit, only_choice, skip_images)


UNIFIED = os.getenv("BENCHMARK_SOURCE", "dataset_all" if os.getenv("BENCHMARK_DB_HOST") else "") == "dataset_all"
QUESTION_TABLE = "dataset.questions" if UNIFIED else "public.questions"


def _load_eligible(conn, subject=None, limit=0, only_choice=True, skip_images=True):
    sql = [
        "SELECT id, subject, question_type, stem, options, answer_keys,",
        "       cardinality(images) AS image_count",
        "FROM public.questions",
        "WHERE is_active = true",
        "  AND cardinality(answer_keys) >= 1",
    ]
    params = []
    if subject:
        sql.append("  AND subject = %s")
        params.append(subject)
    if only_choice:
        sql.append("  AND question_type = 'single_choice'")
    if skip_images:
        sql.append("  AND COALESCE(cardinality(images), 0) = 0")
    sql.append("ORDER BY id")
    questions = []
    for row in conn.execute("\n".join(sql), params):
        question = Question.from_db_row(row)
        if question.is_answerable:
            questions.append(question)
            if limit and len(questions) >= limit:
                break
    return questions


# 可评测口径与 Question.is_answerable 一致：单选 + 无图 + 单字母答案 + 答案在选项里 + 至少两个选项
_STATS_SQL = """
    SELECT subject,
           count(*) FILTER (WHERE is_active) AS total,
           count(*) FILTER (
               WHERE is_active
                 AND question_type = 'single_choice'
                 AND COALESCE(cardinality(images), 0) = 0
                 AND cardinality(answer_keys) = 1
                 AND stem ~ '[^[:space:]]'
                 AND NOT EXISTS (
                     SELECT 1 FROM jsonb_array_elements(options) AS option
                     WHERE COALESCE(option ->> 'text', '') !~ '[^[:space:]]')
                 AND upper(answer_keys[1]) ~ '^[A-Z]$'
                 AND jsonb_typeof(options) = 'array'
                 AND jsonb_array_length(options) >= 2
                 AND upper(answer_keys[1]) = ANY (
                     SELECT upper((option ->> 'label')) FROM jsonb_array_elements(options) AS option)
           ) AS answerable
    FROM public.questions
    GROUP BY subject
"""


def subject_stats(host=None, password=None, use_cache=True) -> list:
    """各学科题量与可评测题量（单选 + 无图 + 有答案），供 /api/subjects 使用。

    优先用一条 SQL 聚合；SQL 失败（列类型与预期不符等）时退回逐题统计。结果缓存 60 秒。
    """
    if use_cache and STATS_CACHE["value"] is not None and time.monotonic() < STATS_CACHE["expires"]:
        return STATS_CACHE["value"]
    with connection(read_only=True, host=host, password=password) as conn:
        if UNIFIED:
            from backend.bank import counts_by_subject
            result = counts_by_subject(conn)
            if use_cache:
                STATS_CACHE.update(expires=time.monotonic() + STATS_TTL_SECONDS, value=result)
            return result
        counts = _stats_by_sql(conn)
        if counts is None:
            counts = {}
            for question in _load_eligible(conn):
                counts[question.subject_code] = counts.get(question.subject_code, 0) + 1
        rows = conn.execute(
            "SELECT subject, count(*) AS total FROM public.questions WHERE is_active GROUP BY subject"
        ).fetchall()
    by_code = {r["subject"]: r for r in rows}
    out = []
    for code in SUBJECT_ORDER + sorted(c for c in by_code if c and c not in SUBJECT_ORDER):
        r = by_code.get(code)
        total = int(r["total"]) if r else 0
        eligible = int(counts.get(code, 0))
        out.append({
            "code": code,
            "name": SUBJECT_CN.get(code, code),
            "total": total,
            "answerable": eligible,
            "excluded": total - eligible,
            "difficulties": [],  # 题库暂无难度字段
        })
    if use_cache:
        STATS_CACHE.update(expires=time.monotonic() + STATS_TTL_SECONDS, value=out)
    return out


def _stats_by_sql(conn) -> dict | None:
    try:
        with conn.transaction():
            rows = conn.execute(_STATS_SQL).fetchall()
        return {row["subject"]: int(row["answerable"]) for row in rows}
    except Exception:
        return None


def ping(host=None, password=None) -> bool:
    """连通性自检。"""
    with connection(read_only=True, host=host, password=password) as conn:
        conn.execute("SELECT 1").fetchone()
    return True

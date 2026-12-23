# -*- coding: utf-8 -*-
"""启动后端服务：python 后端核心/代码/run_server.py

推荐用虚拟环境启动（Python 3.12）：
  后端核心\\.venv\\Scripts\\python 后端核心/代码/run_server.py

环境变量：
  BENCHMARK_DB_HOST / BENCHMARK_APP_PASSWORD   题库连接（必需）
  BENCHMARK_RUN_STORE                          local（默认）/ postgres
  BENCHMARK_API_TOKEN / BENCHMARK_CORS_ORIGINS 联机时的访问控制（可选）
  PORT                                         默认 8000
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))            # 后端核心/代码
sys.path.insert(0, os.path.dirname(BASE_DIR) if os.path.basename(BASE_DIR) == "backend" else BASE_DIR)
from backend import PROJECT_DIR as ROOT
PYLIBS = os.path.join(ROOT, ".pylibs")
if os.path.isdir(PYLIBS):
    # 只作兜底放在末尾：虚拟环境 / 系统 Python 里装好的依赖优先；
    # .pylibs 里的二进制是为特定 Python 版本编译的，换解释器时不能被优先加载
    sys.path.append(PYLIBS)

import logging  # noqa: E402
import argparse

import uvicorn  # noqa: E402

from backend.env import load_env  # noqa: E402
from backend.logging_setup import setup_logging  # noqa: E402

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="课程评测后端")
    parser.add_argument("--demo", action="store_true", help="使用内置示例题和 Mock，隔离保存演示任务")
    if parser.parse_args().demo:
        os.environ["BENCHMARK_DEMO"] = "1"
load_env()          # 读取 后端核心/.env
setup_logging()     # 日志同时写 后端核心/日志/后端.log

from backend.api import BACKEND_VERSION, DEMO_MODE, app  # noqa: E402

if __name__ == "__main__":
    host = os.environ.get("BENCHMARK_HOST", "127.0.0.1")
    logging.getLogger("benchmark.server").info(
        "后端服务 v%s 启动，http://%s:%s  存储=%s", BACKEND_VERSION, host,
        os.environ.get("PORT", "8000"), "离线演示" if DEMO_MODE else os.environ.get("BENCHMARK_RUN_STORE", "local"))
    uvicorn.run(app, host=host, port=int(os.environ.get("PORT", "8000")))

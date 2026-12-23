# -*- coding: utf-8 -*-
"""一键跑测试：python 后端核心/代码/run_tests.py

- 不连数据库也能跑：默认只跑本地存储 + Mock 模型的用例。
- 装了 pgserver（pip install pgserver）并设置 BENCHMARK_TEST_PG=1 时，会临时拉起一个
  嵌入式 PostgreSQL，额外跑 db_repo / db_store 的集成用例。
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))      # 后端核心/代码
sys.path.insert(0, os.path.dirname(BASE_DIR) if os.path.basename(BASE_DIR) == "backend" else BASE_DIR)
from backend import PROJECT_DIR as ROOT
PYLIBS = os.path.join(ROOT, ".pylibs")
if os.path.isdir(PYLIBS):
    sys.path.append(PYLIBS)      # 兜底，优先用虚拟环境里的依赖

import pytest  # noqa: E402

if __name__ == "__main__":
    sys.exit(pytest.main([os.path.join(BASE_DIR, "tests"), "-q", *sys.argv[1:]]))

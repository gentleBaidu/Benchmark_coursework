# -*- coding: utf-8 -*-
"""测试环境准备：把 代码/ 加入 sys.path；项目 .pylibs 只作兜底放在末尾（优先用虚拟环境里的依赖）。"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 后端核心/代码
sys.path.insert(0, os.path.dirname(BASE_DIR) if os.path.basename(BASE_DIR) == "backend" else BASE_DIR)
from backend import PROJECT_DIR as ROOT
PYLIBS = os.path.join(ROOT, ".pylibs")
if os.path.isdir(PYLIBS) and PYLIBS not in sys.path:
    sys.path.append(PYLIBS)

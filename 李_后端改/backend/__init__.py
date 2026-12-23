# -*- coding: utf-8 -*-
"""源码目录和独立提交目录共用同一套后端。"""
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parent
_STANDALONE = (_PACKAGE / "run_server.py").is_file()
CONFIG_DIR = _PACKAGE if _STANDALONE else _PACKAGE.parent.parent
PROJECT_DIR = CONFIG_DIR if _STANDALONE else CONFIG_DIR.parent

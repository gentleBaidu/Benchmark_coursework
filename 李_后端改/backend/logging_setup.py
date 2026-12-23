# -*- coding: utf-8 -*-
"""日志配置：控制台之外再写一份文件，方便排查。

日志位置：后端核心/日志/后端.log（单文件 2MB，保留 3 份）
"""
import logging
import os
from logging.handlers import RotatingFileHandler

from backend import CONFIG_DIR

LOG_DIR = os.path.join(CONFIG_DIR, "日志")
LOG_PATH = os.path.join(LOG_DIR, "后端.log")


def setup_logging(level: int = logging.INFO) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    root = logging.getLogger()
    if getattr(root, "_benchmark_handler", None):
        return
    handler = RotatingFileHandler(LOG_PATH, maxBytes=2 * 1024 * 1024,
                                  backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s - %(message)s"))
    root.addHandler(handler)
    root.setLevel(level)
    root._benchmark_handler = handler  # 防止重复添加

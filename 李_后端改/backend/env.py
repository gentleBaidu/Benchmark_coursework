# -*- coding: utf-8 -*-
"""读取 后端核心/.env，避免每次启动都手敲环境变量。

规则：不覆盖已经存在的环境变量；支持 # 注释、空行、单双引号。
"""
import os

from backend import CONFIG_DIR

ENV_PATH = os.path.join(CONFIG_DIR, ".env")


def load_env(path: str = ENV_PATH) -> int:
    """返回新设置的环境变量数量。"""
    if not os.path.exists(path):
        return 0
    count = 0
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
                count += 1
    return count

"""从交付版根目录启动。默认离线演示，正式模式不会自动开始推理。"""
import argparse
import os
import runpy
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
os.chdir(root)
parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=("demo","dev","test","check"), nargs="?", default="demo")
mode = parser.parse_args().mode
sys.argv = ["run_server.py"]
if mode == "check":
    for key in list(os.environ):
        if key.startswith("BENCHMARK_"):
            del os.environ[key]
    sys.argv = ["run_tests.py","-p","no:cacheprovider","--tb=short"]
    runpy.run_path("backend/run_tests.py",run_name="__main__")
    sys.exit(0)

os.environ.update(BENCHMARK_AUTO_RESUME="0", BENCHMARK_HOST="127.0.0.1",
                  BENCHMARK_RUN_STORE="local", BENCHMARK_DEMO="1" if mode=="demo" else "0",
                  BENCHMARK_LOCAL_MODELS="1", BENCHMARK_SOURCE="dataset_all",
                  BENCHMARK_EVAL_SPLIT="dev" if mode=="dev" else "test")
if mode=="demo":
    sys.argv.append("--demo")
print("模式",mode,"；启动服务不会自动提交任务。",flush=True)
runpy.run_path("backend/run_server.py",run_name="__main__")

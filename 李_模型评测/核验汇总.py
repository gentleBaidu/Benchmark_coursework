"""只读取已发布汇总表，不访问数据库或模型。"""
from pathlib import Path
import csv
root = Path(__file__).resolve().parent
def load(path, n):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    by_model = {r["模型"]: r for r in rows}
    if len(rows) != n or len(by_model) != n:
        raise ValueError(path)
    return by_model

ten = root / "02_十模型对比"
six = load(root / "01_六模型成绩/正式测试成绩.csv", 6)
all_models = load(ten / "正式成绩.csv", 10)
for name, row in all_models.items():
    if int(row["应测"]) != 10000 or int(row["有效"]) + int(row["异常"]) != 10000:
        raise ValueError(name)
    if int(row["正确"]) + int(row["答错"]) != int(row["有效"]):
        raise ValueError(name)
    macro = sum(float(row[k]) for k in ("单选","多选","填空")) / 3
    if abs(macro - float(row["题型宏平均"])) > 1e-6:
        raise ValueError(name)
for name, row in six.items():
    if any(row[k] != all_models[name][k] for k in ("有效","正确","异常")):
        raise ValueError(name)
for file, key, count in [("十模型共同有效题对比.csv", "应测", 6872), ("全模型四轮同题对比.csv", "共同有效", 1864)]:
    data = load(ten / file, 10)
    if data.keys() != all_models.keys() or any(int(r[key]) != count for r in data.values()):
        raise ValueError(file)
print("通过：六模型与十模型计数一致，正式题型宏平均、6872题及1864题对照表检查通过。")

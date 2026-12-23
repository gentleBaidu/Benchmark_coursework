"""仅用于离线联调的内置题库。"""
from backend.models import Question, SUBJECT_CN


def questions(subject):
    if subject == "math":
        return [Question(id=f"demo-math-{n}", subject="数学", subject_code=subject,
                         stem=f"{n} + {n + 1} 等于多少？",
                         options={k: str(2 * n + 1 + (i - n) % 4) for i, k in enumerate("ABCD")},
                         answer="ABCD"[n % 4], qtype="单选题") for n in range(1, 21)]
    if subject != "history":
        raise ValueError("离线演示提供历史和数学两科")
    data = [
        ("辛亥革命爆发于哪一年？", "1840年 1895年 1911年 1919年", "C"),
        ("秦始皇建立的是哪个朝代？", "秦朝 唐朝 宋朝 明朝", "A"),
        ("《史记》的作者是？", "班固 司马迁 司马光 孔子", "B"),
        ("郑和下西洋发生在哪个朝代？", "汉朝 唐朝 宋朝 明朝", "D"),
        ("五四运动爆发于哪一年？", "1919年 1921年 1931年 1949年", "A"),
    ]
    return [Question(id=f"demo-history-{i}", subject="历史", subject_code=subject, stem=stem,
                     options=dict(zip("ABCD", options.split())), answer=answer, qtype="单选题")
            for i, (stem, options, answer) in enumerate(data, 1)]


def subjects():
    rows = []
    for code in ("history", "math"):
        count = len(questions(code))
        rows.append(dict(code=code, name=SUBJECT_CN[code], total=count, answerable=count, excluded=0, difficulties=[]))
    return rows

"""对照数据库组交付的课程范围清单核验题号，不用当前题库倒推历史成绩。"""
import json
import os
from collections import defaultdict

from backend import CONFIG_DIR, db_repo


class ManifestError(ValueError):
    pass


def _unique(pairs):
    data = {}
    for key, value in pairs:
        if not key.strip() or key != key.strip() or key in data:
            raise ManifestError("清单字段、学科和组号应非空、无首尾空格且不能重复")
        data[key] = value
    return data


def load_manifest():
    filename = os.getenv("BENCHMARK_CLASS_MANIFEST", "").strip()
    if not filename:
        return None
    try:
        raw = (CONFIG_DIR / filename).read_text(encoding="utf-8-sig")
        data = json.loads(raw, object_pairs_hook=_unique)
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ManifestError("无法读取全班题号清单，请核对路径和 JSON 格式") from None
    if (not isinstance(data, dict) or not isinstance(data.get("version"), str)
            or not data["version"].strip() or not isinstance(data.get("subjects"), dict)
            or not data["subjects"]):
        raise ManifestError("全班清单缺少版本或学科")
    seen = set()
    for groups in data["subjects"].values():
        if not isinstance(groups, dict) or not groups:
            raise ManifestError("清单中每个学科必须包含组号")
        for ids in groups.values():
            if not isinstance(ids, list) or not ids:
                raise ManifestError("清单中每组必须提供题号数组")
            for qid in ids:
                if not isinstance(qid, str) or not qid.strip() or qid in seen:
                    raise ManifestError("清单题号应为全局唯一的非空字符串")
                seen.add(qid)
    return data


def audit(manifest, version, selected):
    """selected 是学科代码到实际题号列表的映射，输出只给数量，不下发全量清单。"""
    expected = manifest["subjects"] if manifest else {}
    rows = []
    for code in sorted(set(expected) | set(selected)):
        ids = selected.get(code, [])
        actual = set(ids)
        groups = []
        for name, required in expected.get(code, {}).items():
            covered = len(actual.intersection(required))
            groups.append({"group": name, "expected": len(required), "covered": covered,
                           "missing": len(required) - covered})
        target = sum(g["expected"] for g in groups)
        covered = sum(g["covered"] for g in groups)
        rows.append({"subject": code, "selected": len(ids), "duplicates": len(ids) - len(actual),
                     "expected": target if manifest else None, "groups": groups,
                     "missing": target - covered if manifest else None,
                     "unexpected": len(actual) - covered if manifest else None})
    if not manifest:
        reason = "no_manifest"
    elif version != manifest["version"]:
        reason = "version_mismatch"
    elif any(r["missing"] or r["unexpected"] or r["duplicates"] for r in rows):
        reason = "question_mismatch"
    else:
        reason = None
    return {"verified": reason is None, "reason": reason, "dataset_version": version,
            "expected_version": manifest["version"] if manifest else None, "subjects": rows}


def live_coverage():
    manifest = load_manifest()
    selected = defaultdict(list)
    for q in db_repo.load_from_db():
        selected[q.subject_code].append(q.id)
    return audit(manifest, os.getenv("BENCHMARK_DATASET_VERSION", "").strip() or None, selected)

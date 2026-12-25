"""evals/promptfoo の、LLM を呼ばない部分（データの分割・比較）"""
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("yaml")
EVALS = Path(__file__).parents[2] / "evals" / "promptfoo"
sys.path.append(str(EVALS))

import compare  # noqa: E402
import load_dataset  # noqa: E402


def _rows(n_warn=5, n_safe=6):
    ids = [(f"W{i}", True) for i in range(n_warn)] + [(f"S{i}", False) for i in range(n_safe)]
    return [{"scenario_id": s, "language": l, "is_violation": v} for s, v in ids for l in ("ja", "en")]


def test_split_is_deterministic_and_balanced():
    a, b = load_dataset.split_scenarios(_rows()), load_dataset.split_scenarios(_rows()[::-1])
    assert a == b
    assert sum(v == "dev" for k, v in a.items() if k[0] == "W") == 3
    assert sum(v == "dev" for k, v in a.items() if k[0] == "S") == 3


def test_extra_posts_are_valid_and_new_scenarios():
    rows = load_dataset.read_rows(EVALS / "extra" / "extra_posts.jsonl")
    articles = json.loads(load_dataset.ARTICLES.read_text(encoding="utf-8"))["articles"]
    assert len(load_dataset.to_testcases(rows, {a["id"] for a in articles})) == len(rows)
    assert all(r["scenario_id"][0] in "EI" for r in rows)


def _write(path, posts):
    """posts: {id: (言語, 正解, 判定)}。判定 None は失敗"""
    path.write_text(json.dumps({"results": {"results": [
        {"vars": {"id": i, "language": lang, "expected_is_violation": exp},
         "response": {"output": {"error": "x"} if got is None else {"error": None, "is_violation": got}}}
        for i, (lang, exp, got) in posts.items()]}}))
    return str(path)


BASE = {"a": ("ja", True, True), "b": ("en", True, False), "c": ("ja", False, True)}


@pytest.mark.parametrize("improved,code", [
    ({"a": ("ja", True, True), "b": ("en", True, True), "c": ("ja", False, False)}, 0),
    # 全体の取りこぼしは同じでも、日本語で増えていれば採用しない
    ({"a": ("ja", True, False), "b": ("en", True, True), "c": ("ja", False, False)}, 1),
    # 判定の失敗は取りこぼしに数える
    ({"a": ("ja", True, None), "b": ("en", True, True), "c": ("ja", False, False)}, 1),
    ({"a": ("ja", True, True)}, 2),
])
def test_compare_exit_code(tmp_path, monkeypatch, improved, code):
    monkeypatch.setattr(sys, "argv", [
        "compare.py", _write(tmp_path / "b.json", BASE), _write(tmp_path / "i.json", improved)])
    assert compare.main() == code

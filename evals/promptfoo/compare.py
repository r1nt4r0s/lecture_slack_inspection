#!/usr/bin/env python3
"""2 つの方式の promptfoo の結果を、同じ投稿どうしで比べ、改善版を採用してよいかを判定する。

使い方（evals/promptfoo/ で）:
    python compare.py output/baseline.json output/improved.json

採用の条件（1 つでも外れたら終了コード 1）:
- 取りこぼしが、全体でもどの言語でも増えていない（判定の失敗も取りこぼしに数える）
- 誤検知が全体で増えていない
両方の結果に同じ id の投稿がそろっていないときは、比べられないので止める。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from summarize import MAIN_LANGS, load_runs


def judge(rec: dict) -> str:
    """tp / fn / fp / tn。結論が出なかった投稿は、警告すべきなら fn、そうでなければ通知されないので tn"""
    expected = bool(rec["vars"]["expected_is_violation"])
    got = not rec["out"].get("error") and bool(rec["out"].get("is_violation"))
    return ("tp" if got else "fn") if expected else ("fp" if got else "tn")


def count(run: dict[str, dict]) -> dict[str, dict[str, int]]:
    stats: dict[str, dict[str, int]] = {}
    for rec in run.values():
        for key in (rec["vars"]["language"], "全体"):
            s = stats.setdefault(key, {"tp": 0, "fn": 0, "fp": 0, "tn": 0})
            s[judge(rec)] += 1
    return stats


def rate(num: int, den: int) -> str:
    return f"{num / den:.3f}" if den else "—"


def recall_gap(stats: dict[str, dict[str, int]]) -> float | None:
    """主要 6 言語の再現率の最大と最小の差"""
    recalls = [s["tp"] / (s["tp"] + s["fn"]) for lang, s in stats.items()
               if lang in MAIN_LANGS and s["tp"] + s["fn"]]
    return max(recalls) - min(recalls) if len(recalls) > 1 else None


def problems(base: dict, new: dict) -> list[str]:
    out = [f"取りこぼしが増えた（{k}: {base[k]['fn']} → {new[k]['fn']}）"
           for k in base if new[k]["fn"] > base[k]["fn"]]
    if new["全体"]["fp"] > base["全体"]["fp"]:
        out.append(f"誤検知が増えた（{base['全体']['fp']} → {new['全体']['fp']}）")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("baseline", type=Path)
    ap.add_argument("improved", type=Path)
    a = ap.parse_args()
    base_run, new_run = load_runs([a.baseline])[0], load_runs([a.improved])[0]
    if set(base_run) != set(new_run):
        print(f"投稿がそろっていない: {len(set(base_run) ^ set(new_run))} 件が片方にしか無い", file=sys.stderr)
        return 2
    base, new = count(base_run), count(new_run)

    print("| 言語 | 取りこぼし | 誤検知 | 再現率 | 適合率 |")
    print("|---|---|---|---|---|")
    for k in sorted(base, key=lambda x: (x == "全体", x)):
        b, n = base[k], new[k]
        print(f"| {k} | {b['fn']} → {n['fn']} | {b['fp']} → {n['fp']} "
              f"| {rate(b['tp'], b['tp'] + b['fn'])} → {rate(n['tp'], n['tp'] + n['fn'])} "
              f"| {rate(b['tp'], b['tp'] + b['fp'])} → {rate(n['tp'], n['tp'] + n['fp'])} |")
    gaps = recall_gap(base), recall_gap(new)
    if None not in gaps:
        print(f"\n- 言語間の再現率の差（最大 − 最小）: {gaps[0]:.3f} → {gaps[1]:.3f}")
    for title, before, after in (("新しい取りこぼし", "tp", "fn"), ("新しい誤検知", "tn", "fp"),
                                 ("直った取りこぼし", "fn", "tp"), ("直った誤検知", "fp", "tn")):
        ids = sorted(i for i in base_run if judge(base_run[i]) == before and judge(new_run[i]) == after)
        print(f"- {title}: {len(ids)} 件" + (f"（{', '.join(ids)}）" if ids else ""))

    bad = problems(base, new)
    print("\n**判定: " + ("採用できる**" if not bad else "採用できない**"))
    for p in bad:
        print(f"- {p}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

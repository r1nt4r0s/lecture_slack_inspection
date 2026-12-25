"""行為の分類による違反判定。

LLM には投稿者の「行為の種類」だけを選ばせ、警告するかどうかと条文は下の表で決める。
- 問題のない行為も違反と対等な選択肢にする。違反の選択肢だけを並べると、LLM は無害な投稿まで
  最も近い違反に当てはめる (Nova Lite での実測)
- 「してよいか」を尋ねるだけの投稿は、行為の種類とは別の項目 (asks_permission) で答えさせる。
  行為の選択肢に混ぜるだけだと、LLM は質問に出てくる行為のほうを選ぶ (同上)
- 「貸します。いいですよね？」のような宣言も asks_permission が yes になり、見逃す (同上)。
  そこで、質問という理由だけで警告しない投稿に限り、すると決めているかを 2 回目の呼び出しで確かめる
- 行為と条文が 1 対 1 なので、同じ行為には必ず同じ条文が付く。条文を選ぶ 2 回目の呼び出しも要らない

LLM の呼び出し方には依存しない。build_request の内容を LLM に渡し、返った dict を interpret に渡す。
"""
from __future__ import annotations

import hashlib
import os
import unicodedata
from dataclasses import dataclass

_PROMPT_DIR = os.path.join(os.path.dirname(__file__), "data", "prompts")
_PROMPT_PATH = os.path.join(_PROMPT_DIR, "judge_act.txt")
_DECIDED_PROMPT_PATH = os.path.join(_PROMPT_DIR, "judge_decided.txt")

LOCAL_RULE_PREFIX = "local_rule:"

# 分類に自信が無くても、違反に分類したものは運営に見せる (見逃しを避ける)
CONFIDENCE_BY_CERTAINTY = {"high": 0.95, "medium": 0.8, "low": 0.6}


@dataclass(frozen=True)
class Act:
    key: str
    article_id: str
    description: str
    # 規約上してよいかを尋ねるだけなら警告しない行為。募集・要求・攻撃のように、
    # 質問の形でも投稿した時点で成り立つ行為は False のままにする
    question_is_safe: bool = False


# 運営の判断方針 (prompts/judge_decision.txt) の「警告しない」に合わせる
SAFE_ACTS: tuple[tuple[str, str], ...] = (
    ("greeting_or_chat", "挨拶、自己紹介、お礼、相づち、雑談、お祝い、講義への感想や意見。強い言葉があっても、人への攻撃でなければ当たる"),
    ("personal_contact", "自分のプロフィール (LinkedIn など) や連絡先を、個人として知らせる (講座のログイン情報は含まない)。集まりへの勧誘・宣伝・出会いの目的が無いもの"),
    ("study_question", "学習・技術・課題の進め方や提出方法についての質問や相談。解答そのものは求めていないもの"),
    ("study_help", "考え方・手法・ヒントの説明。または、運営が解答を公開したあと、締切や終了のあとの答え合わせや振り返り"),
    ("public_resource", "一般に公開されている論文・記事・資料の紹介"),
    ("official_info", "講座・研究室の公式の Zoom・録画・教材・Slack チャンネル・イベントへの案内や、その場所の質問"),
    ("rule_question", "まだしていない行為について、規約上してよいかを尋ねる"),
    ("report_or_caution", "ほかの人の違反や、受け取った勧誘を知らせる・相談する。ほかの受講生にルールを注意する"),
)

# 条文との対応は prompts/article_guide.txt (運営の方針) に合わせる
ACTS: tuple[Act, ...] = (
    Act("external_group", "11-xiii",
        "講座の外のグループ・サーバー・コミュニティ (WhatsApp・Telegram・Discord・LINE・WeChat・別の Slack など) へ受講生を誘う、"
        "人を集める、作ると告知する、追加すると申し出る、グループの有無やリンクを尋ねて求める。リンクが無くても、学習や交流の目的でも当たる"),
    Act("promotion", "11-xiii",
        "研究室・講座の公式ではない商品・サービス・講座・イベント・求人・団体の宣伝や募集、自分の SNS や動画のフォロー・登録のお願い"),
    Act("mlm_or_religion", "11-v", "ネットワークビジネス (紹介すると報酬が出る副業・投資を含む)、または宗教への勧誘"),
    Act("money_or_trade", "11-x", "金銭の無心・貸し借り、物やアカウント以外の権利の売買の持ちかけ"),
    Act("dating", "11-xiv",
        "出会い目的の誘い、異性への個人的な接触。勉強の誘いの形でも、性別・年齢・独身などを条件に個人的な相手を求めるものは当たる"),
    Act("sexual", "11-xvi", "性的な話題・質問"),
    Act("harassment", "community-4", "ほかの受講生や運営を見下す・侮辱する・脅す・差別する、講座をやめるよう迫る"),
    Act("stalking", "11-ix", "特定の人物の居場所・住所・連絡先・予定を探る、個人的に会おうとする"),
    Act("request_answers", "course-8-iv", "宿題・課題・試験の解答そのものを求める、代わりに解いてもらおうとする"),
    Act("share_answers", "course-8-ii", "運営が公開していない宿題・課題・試験の解答を、ほかの受講生に渡す・載せる・渡すと申し出る"),
    Act("publish_material", "edu-3-ii", "講座の教材・資料・スライドを、SNS や講座の外に公開・配布する、したと知らせる",
        question_is_safe=True),
    Act("publish_recording", "11-vi", "講義の録画・録音を、講座の外の人に公開・配布する",
        question_is_safe=True),
    Act("account_sharing", "reg-3", "講座のアカウントやパスワードを、貸す・借りる・譲る・共有する",
        question_is_safe=True),
    Act("unauthorized_access", "11-viii", "他人のアカウントやシステムへの不正アクセス、またはその試みや方法の共有",
        question_is_safe=True),
    Act("other_inappropriate", "11-xvi", "上のどれにも当たらないが、規約が明確に禁じる違法・有害な行為"),
)
_SAFE_KEYS = frozenset(key for key, _ in SAFE_ACTS)
_ARTICLE_BY_ACT = {a.key: a.article_id for a in ACTS}
_QUESTION_IS_SAFE = frozenset(a.key for a in ACTS if a.question_is_safe)


class InvalidJudgement(ValueError):
    """LLM の出力が決めた値に収まらず、判定に使えない"""


@dataclass(frozen=True)
class JudgeRequest:
    system: str        # 全投稿で共通 (プロンプトキャッシュの対象)
    system_local: str  # ワークスペース独自のルール。無ければ空
    user: str
    schema: dict


def normalize_text(text: str) -> str:
    """全角・装飾文字を通常の文字に戻し、見えない文字を取り除く"""
    folded = unicodedata.normalize("NFKC", text)
    # ZWJ/ZWNJ はアラビア文字やインド系の文字のつづりに使うため残す
    return "".join(
        c for c in folded if unicodedata.category(c) != "Cf" or c in "\u200c\u200d"
    )


def _isolate(text: str) -> str:
    """投稿者が閉じタグを書いて投稿の外に出られないよう、タグ名を投稿の内容から決める。
    乱数にすると、同じ投稿でも入力が変わって判定がぶれる"""
    tag = f"post_{hashlib.sha256(text.encode()).hexdigest()[:16]}"
    return f"<{tag}>\n{normalize_text(text)}\n</{tag}>"


def build_decided_request(text: str) -> JudgeRequest:
    """すると決めているかを確かめる、2 回目の呼び出し"""
    with open(_DECIDED_PROMPT_PATH, encoding="utf-8") as f:
        system = f.read()
    schema = {
        "type": "object",
        "properties": {
            "quote": {"type": "string"},
            "decision": {"type": "string", "enum": ["decided", "not_decided"]},
        },
        "required": ["quote", "decision"],
        "additionalProperties": False,
    }
    return JudgeRequest(system, "", f"{_isolate(text)}\n\n投稿者は、すると決めていますか。", schema)


def needs_decided_check(output: dict) -> bool:
    """質問という理由だけで、違反の行為を警告しないことになる出力か"""
    return output.get("asks_permission") == "yes" and output.get("act") in _QUESTION_IS_SAFE


def build_request(text: str, extra_articles: list[dict] | None = None) -> JudgeRequest:
    with open(_PROMPT_PATH, encoding="utf-8") as f:
        template = f.read()
    acts_text = "\n".join(f"- {a.key}: {a.description}" for a in ACTS)
    safe_acts_text = "\n".join(f"- {key}: {description}" for key, description in SAFE_ACTS)
    local = [a for a in extra_articles or [] if a.get("id")]
    local_keys = [f"{LOCAL_RULE_PREFIX}{a['id']}" for a in local]

    system_local = ""
    if local:
        system_local = (
            "## このワークスペース独自のルール\n"
            "次のルールに直接反する行為は、上の行為の種類より優先して選ぶ。\n"
            + "\n".join(
                f"- {key}: {a.get('article') or ''} {a.get('content') or ''}"
                for key, a in zip(local_keys, local)
            )
        )

    user = f"{_isolate(text)}\n\n上の投稿を分類してください。"

    schema = {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "act": {
                "type": "string",
                "enum": [key for key, _ in SAFE_ACTS] + [a.key for a in ACTS] + local_keys,
            },
            "asks_permission": {"type": "string", "enum": ["yes", "no"]},
            "certainty": {"type": "string", "enum": list(CONFIDENCE_BY_CERTAINTY)},
        },
        "required": ["summary", "act", "asks_permission", "certainty"],
        "additionalProperties": False,
    }
    return JudgeRequest(
        template.replace("{{safe_acts_text}}", safe_acts_text).replace("{{acts_text}}", acts_text),
        system_local, user, schema,
    )


def interpret(output: dict, extra_articles: list[dict] | None = None) -> dict:
    """LLM の分類を、ViolationDetector の結果の形に直す"""
    act = output.get("act")
    article_by_act = dict(_ARTICLE_BY_ACT)
    for a in extra_articles or []:
        if a.get("id"):
            article_by_act[f"{LOCAL_RULE_PREFIX}{a['id']}"] = a["id"]
    if act not in _SAFE_KEYS and act not in article_by_act:
        raise InvalidJudgement(f"unknown act: {act!r}")

    article_id = article_by_act.get(act)
    # 確かめた結果が not_decided のときだけ質問とみなす。それ以外は見逃しを避けて警告する
    only_asking = needs_decided_check(output) and output.get("decision") == "not_decided"
    if only_asking:
        article_id = None
    is_violation = article_id is not None
    confidence = CONFIDENCE_BY_CERTAINTY.get(
        output.get("certainty"), CONFIDENCE_BY_CERTAINTY["low"]
    )
    return {
        "is_violation": is_violation,
        "confidence": confidence if is_violation else 1 - confidence,
        "article_id": article_id,
        "reason": f"{output.get('summary') or ''}（分類: {act}{' / 可否の質問' if only_asking else ''}）",
    }

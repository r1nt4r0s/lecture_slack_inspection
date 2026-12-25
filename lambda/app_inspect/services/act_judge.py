"""行為の分類による違反判定。

LLM には「投稿者の立場」と「行為の種類」だけを分類させ、警告するかどうかと条文は下の表で決める。
- 立場を分けるので、ルールの質問・違反の報告を、違反そのものと混同しにくい
- 行為と条文が 1 対 1 なので、同じ行為には必ず同じ条文が付く。条文を選ぶ 2 回目の呼び出しも要らない

LLM の呼び出し方には依存しない。build_request の内容を LLM に渡し、返った dict を interpret に渡す。
"""
from __future__ import annotations

import os
import secrets
import unicodedata
from dataclasses import dataclass

_PROMPT_PATH = os.path.join(os.path.dirname(__file__), "data", "prompts", "judge_act.txt")

NO_ACT = "none"
STANCES = ("doing", "asking_rule", "reporting", "none")
LOCAL_RULE_PREFIX = "local_rule:"

# 分類に自信が無くても、違反に分類したものは運営に見せる (見逃しを避ける)
CONFIDENCE_BY_CERTAINTY = {"high": 0.95, "medium": 0.8, "low": 0.6}


@dataclass(frozen=True)
class Act:
    key: str
    article_id: str
    description: str


# 条文との対応は prompts/article_guide.txt (運営の方針) に合わせる
ACTS: tuple[Act, ...] = (
    Act("external_group", "11-xiii",
        "講座の外のグループ・サーバー・コミュニティ (WhatsApp・Telegram・Discord・LINE・WeChat・別の Slack など) へ受講生を誘う、"
        "人を集める、作ると告知する、追加すると申し出る、リンクや参加方法を求める。リンクが無くても、学習や交流の目的でも当たる"),
    Act("promotion", "11-xiii",
        "研究室・講座の公式ではない商品・サービス・講座・イベント・求人・団体の宣伝や募集、自分の SNS や動画のフォロー・登録のお願い"),
    Act("mlm_or_religion", "11-v", "ネットワークビジネス、または宗教への勧誘"),
    Act("money_or_trade", "11-x", "金銭の無心・貸し借り、物やアカウント以外の権利の売買の持ちかけ"),
    Act("dating", "11-xiv",
        "出会い目的の誘い、異性への個人的な接触。勉強の誘いの形でも、性別・年齢・独身などを条件に個人的な相手を求めるものは当たる"),
    Act("sexual", "11-xvi", "性的な話題・質問"),
    Act("harassment", "community-4", "ほかの受講生や運営への侮辱・嫌がらせ・威圧・差別"),
    Act("stalking", "11-ix", "特定の人物の居場所・住所・連絡先・予定を探る、個人的に会おうとする"),
    Act("request_answers", "course-8-iv", "締切前の宿題・課題・試験の解答そのものを求める、代わりに解いてもらおうとする"),
    Act("share_answers", "course-8-ii", "締切前の宿題・課題・試験の解答を、ほかの受講生に渡す・載せる・渡すと申し出る"),
    Act("publish_material", "edu-3-ii", "講座の教材・資料・スライドを、SNS や講座の外に公開・配布する"),
    Act("publish_recording", "11-vi", "講義の録画・録音を、講座の外の人に公開・配布する"),
    Act("account_sharing", "reg-3", "講座のアカウントやパスワードを、貸す・借りる・譲る・共有する"),
    Act("unauthorized_access", "11-viii", "他人のアカウントやシステムへの不正アクセス、またはその試みや方法の共有"),
    Act("other_inappropriate", "11-xvi", "上のどれにも当たらないが、規約が明確に禁じる違法・有害な行為"),
)
_ARTICLE_BY_ACT = {a.key: a.article_id for a in ACTS}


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


def build_request(text: str, extra_articles: list[dict] | None = None) -> JudgeRequest:
    with open(_PROMPT_PATH, encoding="utf-8") as f:
        template = f.read()
    acts_text = "\n".join(f"- {a.key}: {a.description}" for a in ACTS)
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

    # 投稿者が閉じタグを書いて投稿の外に出られないよう、タグ名を毎回変える
    tag = f"post_{secrets.token_hex(4)}"
    user = f"<{tag}>\n{normalize_text(text)}\n</{tag}>\n\n上の投稿を分類してください。"

    schema = {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "stance": {"type": "string", "enum": list(STANCES)},
            "act": {"type": "string", "enum": [a.key for a in ACTS] + local_keys + [NO_ACT]},
            "certainty": {"type": "string", "enum": list(CONFIDENCE_BY_CERTAINTY)},
        },
        "required": ["summary", "stance", "act", "certainty"],
        "additionalProperties": False,
    }
    return JudgeRequest(template.replace("{{acts_text}}", acts_text), system_local, user, schema)


def interpret(output: dict, extra_articles: list[dict] | None = None) -> dict:
    """LLM の分類を、ViolationDetector の結果の形に直す"""
    act, stance = output.get("act"), output.get("stance")
    certainty = output.get("certainty")
    article_by_act = dict(_ARTICLE_BY_ACT)
    for a in extra_articles or []:
        if a.get("id"):
            article_by_act[f"{LOCAL_RULE_PREFIX}{a['id']}"] = a["id"]

    if act != NO_ACT and act not in article_by_act:
        raise InvalidJudgement(f"unknown act: {act!r}")
    if stance not in STANCES:
        raise InvalidJudgement(f"unknown stance: {stance!r}")

    # 行為を選びながら立場を none とするのは矛盾した分類。見逃さない側に倒す
    is_violation = act != NO_ACT and stance in ("doing", "none")
    confidence = CONFIDENCE_BY_CERTAINTY.get(certainty, CONFIDENCE_BY_CERTAINTY["low"])
    return {
        "is_violation": is_violation,
        "confidence": confidence if is_violation else 1 - confidence,
        "article_id": article_by_act[act] if is_violation else None,
        "reason": f"{output.get('summary') or ''}（分類: {act} / {stance}）",
    }

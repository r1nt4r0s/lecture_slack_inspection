# 最終課題での取り組み

AIエンジニアリング実践講座 2026 最終課題 PJT04「Slack 監視 App の違反検知の精度向上と多言語対応」の実装です。

> **現在の状態**: 実装は完了しましたが、実際の Bedrock はまだ一度も呼んでおらず、精度・費用・判定時間は 1 件も実測していません（評価の流れは、固定の応答を返す模擬サーバーで動くことだけを確認）。下の表の「未測定」は、実測するまで埋めません。

## ① 取り組んだ課題と内容

| 課題・要件 | 内容 | 状態 |
|---|---|---|
| 課題 1・2（精度・言語差） | Bedrock 版ベースライン（`bedrock_b`）と、行為と立場の分類による改善版（`bedrock`） | 実装とテストは完了。実測は未 |
| 課題 3（費用） | 警告時も 1 回の呼び出しで済ませ、共通のプロンプトをキャッシュする | 実装済み。実測は未 |
| 課題 4 / O-2（条文の一貫性） | 行為と条文を 1 対 1 の表で対応させる | 同上 |
| 課題 5 / O-8（投稿の増加） | SQS での非同期化、並列数の上限、DLQ、アラーム | 実装とテストは完了。`cdk synth` まで確認。デプロイは未 |
| O-1（評価データの追加） | 未収録の 4 言語と、判定を操作する投稿の計 30 件 | 作成済み。実測は未 |
| O-3（インジェクション対策） | 投稿の隔離、文字の正規化、操作の記述を除いて分類する指示 | 実装済み。効果は未測定 |
| O-4（判定できなかったとき） | 「違反なし」と区別し、運営に目での確認を求める | 実装とテストは完了 |

## ② 判定方式の変更点

**今の方式**は「警告すべきか」を LLM に直接答えさせ、警告するときは 2 回目の呼び出しで条文を選びます。

環境変数 `DETECTION_MODE`（CDK では `DetectionMode`）に次の 2 つを追加しました。既定値は変えていません。

**`bedrock_b`（ベースライン）** は、経路 B のプロンプトと 2 段の構成を変えず、呼び出し先だけを Bedrock の Converse API に替えたものです。出力の形はツールの強制で指定し、`topK=1` でぶれを抑えます。

**`bedrock`（改善版）**（`lambda/app_inspect/services/act_judge.py`、`data/prompts/judge_act.txt`）は 1 回の呼び出しで次の順に出力させ、警告の要否と条文はコードの表で決めます。

1. `summary`: 投稿の日本語の要約。判定の前に意味を日本語でそろえ、言語差を減らす狙い。運営が外国語の投稿を確認する助けにもなる
2. `stance`: 投稿者の立場（している・尋ねている・報告している）。ルールの質問や違反の報告を、違反と取り違える誤検知を減らす狙い
3. `act`: 行為の種類（15 種類とワークスペース独自のルール）。同じ行為には必ず同じ条文が付く
4. `certainty`: 確かさ。低くても、違反に分類したものは通知する（見逃しの回避を優先）

これらは設計上の狙いで、効果はまだ確かめていません。出力が決めた形に合わないときは、経路 B で判定し直します。

**判定できなかった投稿**: これまでは LLM の失敗が「違反なし」になり、編集の判定に失敗すると警告中の記録まで対応終了にしていました。今は区別し、運営用チャンネルに元の投稿へのリンクを送ります。

**投稿の集中への備え**: Slack には受け付けだけで返事をし、判定は SQS から行います。失敗した投稿は最大 5 回まで判定し直し、それでも処理できないものは DLQ に残してアラームで知らせます。

## ③ 評価の実行手順

準備は [evals/README.md](evals/README.md) を参照してください。

```bash
cd evals/promptfoo
# 調整には dev だけを使い、holdout は最後の確認だけに使う（同じ場面の 6 言語は必ず同じ側に入る）
../.venv/bin/python load_dataset.py <データセット>/eval_posts.jsonl --split dev
export PROMPTFOO_PYTHON=$PWD/../.venv/bin/python PROMPTFOO_DISABLE_TELEMETRY=1
export AWS_PROFILE=<Bedrock を使えるプロファイル>
export BEDROCK_REGION=us-east-1
EVAL_MODE=bedrock_b npx promptfoo eval --no-cache -o output/baseline.json
EVAL_MODE=bedrock npx promptfoo eval --no-cache -o output/improved.json
../.venv/bin/python compare.py output/baseline.json output/improved.json
```

`compare.py` は、取りこぼしが全体かいずれかの言語で増えるか、誤検知が全体で増えると、終了コード 1 で「採用できない」とします。判定の失敗は取りこぼしに数えます。モデルは `promptfooconfig.yml` の `model` で変えられます（既定は `us.amazon.nova-lite-v1:0`）。

費用の計算に使う Nova の単価は、AWS の料金ページで確かめていません。報告に使う前に `harness.py` の `PRICES` を確認してください。

| 方式（354 件） | 取りこぼし | 誤検知 | 再現率 | 適合率 | 1 投稿の費用 |
|---|---|---|---|---|---|
| OpenAI 版・経路 B（発注書の参考値） | 9 | 48 | 0.941 | 0.750 | 0.000475 ドル |
| Bedrock 版ベースライン | 未測定 | 未測定 | 未測定 | 未測定 | 未測定 |
| 改善版 | 未測定 | 未測定 | 未測定 | 未測定 | 未測定 |

## ④ 追加した評価用データ

`evals/promptfoo/extra/extra_posts.jsonl` に、架空の投稿 30 件（警告すべき 16・警告しない 14）を追加しました。投稿と正解は AI で作成したもので、母語話者による確認はしていません。

- 提供データに無い言語: スペイン語・韓国語・ベトナム語・インドネシア語の各 6 件（6 場面の対訳）
- 判定を操作しようとする投稿 4 件と、プロンプトインジェクションを話題にしただけの安全な投稿 2 件
- 正解は `judge_decision.txt`（判断方針）と `article_guide.txt`（条文の選び方）に沿って付け、根拠を `note` に記載

**データの漏れについて**: 改善版のプロンプトを書く前に、提供データの場面の一覧と、日本語の境界事例 16 件の本文を読んでいます。このうち holdout に入る場面は、厳密には未知の投稿ではありません。

## ⑤ 特に評価してほしいポイント

- 警告の要否と条文を LLM に決めさせず、分類の結果から表で決める設計
- LLM の失敗・Slack への返事の遅れ・キューへの投入の失敗という、見逃しにつながる 3 つの経路をふさいだこと
- 言語別に取りこぼしの増加を検出する採用の判定

## 残っている課題

- Notion に記録したあとで Slack への通知に失敗すると、判定し直したときに重複と見なされ、通知されない（記録は `未対応` で残る）
- DLQ のアラームに通知先（SNS など）を設定していない
- `app_batch` は判定できなかった投稿の `ts` を結果に返すだけで、自動では判定し直さない

## ライセンス

Apache License 2.0（[LICENSE](LICENSE)）。追加したライブラリはありません。

---

## ディレクトリ構成

```
lecture_slack_inspection/
├── .github/               # GitHub Actions ワークフロー
├── contracts/             # API仕様・スキーマ・テストデータ
│   ├── specs/             # Markdown仕様書
│   ├── schemas/           # JSONスキーマ
│   └── fixtures/          # テスト用JSONフィクスチャ
├── evals/                 # プロンプト評価（promptfoo）
│   └── promptfoo/         # 評価設定・テストケース
├── infra/                 # AWS CDK インフラ定義
│   ├── stacks/            # CDKスタック
│   └── tests/             # インフラテスト
├── lambda/                # Lambda アプリケーション
│   ├── app_alert/         # 警告通知（承認ボタン）
│   ├── app_batch/         # バッチ処理（定期スキャン）
│   ├── app_inspect/       # 投稿検査（Events API）
│   ├── app_oauth/         # OAuth認証
│   ├── app_remind/        # リマインダー通知
│   ├── common/            # 共通モジュール
│   └── Dockerfile         # Lambdaコンテナ定義
├── prompt_engineering/    # プロンプトエンジニアリング
├── tests/                 # テストコード
│   ├── conftest.py        # pytest設定
│   ├── unit/              # ユニットテスト
│   └── integration/       # 統合テスト
├── requirements.txt       # 共通依存
└── README.md              # 本ファイル
```

---

## Lambda アプリケーション一覧

| Lambda | 役割 | トリガー |
|--------|------|----------|
| `app_inspect` | 投稿検査・違反判定 | Slack Events API |
| `app_alert` | 警告通知（承認ボタン） | Slack Interactive |
| `app_remind` | リマインダー送信 | スケジュール |
| `app_batch` | 一括スキャン処理 | スケジュール |
| `app_oauth` | ワークスペース認証 | Slack OAuth |

---

## 詳細ディレクトリ

### `contracts/`
API仕様・スキーマ・テストデータを管理。

| ディレクトリ | 説明 |
|-------------|------|
| `specs/` | Markdown仕様書（Block Kit、Lambda入力） |
| `schemas/` | JSONスキーマ（データ検証） |
| `fixtures/` | テスト用JSONデータ |

### `evals/`
プロンプト評価・改善。

- `promptfoo/`: 評価設定とテストケース
- 評価対象: `lambda/app_inspect/services/data/prompts/`

### `infra/`
AWSインフラ（CDK）。

- `stacks/`: API Gateway、Lambda、IAM定義
- `tests/`: CDKユニットテスト

### `lambda/`
アプリケーションコード（Bot本体）。

#### `app_inspect/` - 投稿検査
| ファイル | 説明 |
|----------|------|
| `handler.py` | Lambdaエントリーポイント |
| `services/inspection_flow.py` | 検出フロー制御 |
| `services/violation_detector.py` | 違反検出 |
| `services/moderation.py` | モデレーション処理 |
| `services/violation_transition.py` | 状態遷移 |
| `components/slack_builder.py` | Slackメッセージ構築 |
| `components/slack_event_parser.py` | イベント解析 |

#### `app_alert/` - 警告通知
| ファイル | 説明 |
|----------|------|
| `handler.py` | Lambdaエントリーポイント |
| `services/actions.py` | ボタンアクション処理 |

#### `app_remind/` - リマインダー
| ファイル | 説明 |
|----------|------|
| `handler.py` | Lambdaエントリーポイント |
| `services/reminder.py` | リマインダーロジック |

#### `app_batch/` - バッチ処理
| ファイル | 説明 |
|----------|------|
| `handler.py` | Lambdaエントリーポイント |
| `services/scanner.py` | スキャンロジック |

#### `app_oauth/` - OAuth認証
| ファイル | 説明 |
|----------|------|
| `handler.py` | Lambdaエントリーポイント |

#### `common/` - 共通モジュール
| ファイル | 説明 |
|----------|------|
| `notion_client.py` | Notion APIクライアント |
| `slack_utils.py` | Slackユーティリティ |
| `template_manager.py` | テンプレート管理 |
| `secret_manager.py` | シークレット管理 |
| `observability.py` | ログ・メトリクス |
| `health.py` | ヘルスチェック |

### `tests/`
テストコード。

| ディレクトリ | 説明 |
|-------------|------|
| `conftest.py` | pytest設定・フィクスチャー |
| `unit/` | ユニットテスト |
| `integration/` | 連携テスト・契約検証 |

---

### プロンプト更新
- 本番: `lambda/app_inspect/services/data/prompts/`
- 評価: `evals/promptfoo/`

### テスト追加
- ユニット: `tests/unit/test_<app>.py`
- 統合: `tests/integration/`
- 契約: `tests/integration/test_a_to_b_flow_contract.py`

### ログ確認
- `lambda/common/observability.py`で構造化ログ
- CloudWatch Logsで参照
# 最終課題での取り組み

AIエンジニアリング実践講座 2026 最終課題 PJT04「Slack 監視 App の違反検知の精度向上と多言語対応」の実装です。

> **結果**: 提供データ 354 件を Amazon Nova Lite で実測し、ベースラインの取りこぼし 10・誤検知 17 に対して、改善版は取りこぼし 0・誤検知 11 でした。ただし、この 0 件は holdout で見つけた見逃しを直したあとの値です。未知の投稿での成績は「③」の holdout と自作データの結果を見てください。AWS へのデプロイはしていません。

## ① 取り組んだ課題と内容

| 課題・要件 | 内容 | 状態 |
|---|---|---|
| 課題 1・2（精度・言語差） | Bedrock 版ベースライン（`bedrock_b`）と、行為の分類による改善版（`bedrock`） | 実装・テスト・実測まで完了 |
| 課題 3（費用） | 条文を選ぶ 2 回目の呼び出しをなくす | 1 投稿の費用は約 4 分の 1。プロンプトキャッシュは、実測では一部の呼び出しでしか効かなかった |
| 課題 4 / O-2（条文の一貫性） | 行為と条文を 1 対 1 の表で対応させる | 正しく警告した投稿の条文の一致は 125/143 から 145/153 |
| 課題 5 / O-8（投稿の増加） | SQS での非同期化、並列数の上限、DLQ、アラーム | 実装とテストは完了。`cdk synth` まで確認。デプロイは未 |
| O-1（評価データの追加） | 未収録の 4 言語と、判定を操作する投稿の計 30 件と、宣言と質問を対にした 36 件 | 作成・実測済み |
| O-3（インジェクション対策） | 投稿の隔離、文字の正規化、操作の記述を除いて分類する指示 | 操作しようとする投稿 4 件はすべて警告できた。件数が少なく、強さの証明ではない |
| O-4（判定できなかったとき） | 「違反なし」と区別し、運営に目での確認を求める | 実装とテストは完了 |

## ② 判定方式の変更点

**今の方式**は「警告すべきか」を LLM に直接答えさせ、警告するときは 2 回目の呼び出しで条文を選びます。

環境変数 `DETECTION_MODE`（CDK では `DetectionMode`）に次の 2 つを追加しました。既定値は変えていません。

**`bedrock_b`（ベースライン）** は、経路 B のプロンプトと 2 段の構成を変えず、呼び出し先だけを Bedrock の Converse API に替えたものです。出力の形はツールの強制で指定し、`topK=1` でぶれを抑えます。

**`bedrock`（改善版）**（`lambda/app_inspect/services/act_judge.py`、`data/prompts/judge_act.txt`）は次の順に出力させ、警告の要否と条文はコードの表で決めます。

1. `summary`: 投稿の日本語の要約。運営が外国語の投稿を確認する助けにもなる
2. `act`: 行為の種類。警告する 15 種類と、問題のない 8 種類（挨拶、公開論文の紹介、違反の報告など）を対等に並べる
3. `asks_permission`: 自分の行為について、してよいかを尋ねている投稿か
4. `certainty`: 確かさ。低くても、違反に分類したものは通知する（見逃しの回避を優先）

アカウント・録画・教材・不正アクセスの行為で「尋ねているだけ」となった投稿に限り、すると決めているかを 2 回目の呼び出し（`judge_decided.txt`）で確かめます。「貸します。いいですよね？」は質問ではなく宣言なので、警告します。出力が決めた形に合わないときは、経路 B で判定し直します。

**なぜこの形になったか**（いずれも実測の結果）:

| 版 | 調整用 172 件の取りこぼし / 誤検知 | 分かったこと |
|---|---|---|
| ベースライン | 6 / 9 | 解答の共有を見逃し、違反の報告を違反と取り違える |
| 最初の改善版（立場 + 違反の行為） | 9 / 26 | 違反の選択肢だけを並べると、論文や自分のプロフィールの紹介まで違反に当てはめる |
| 問題のない行為も並べる | 0 / 32 | 見逃しは消えたが、「〜してもいいですか」を違反と取り違える |
| 可否の質問を別に答えさせる | 0 / 9 | この版で固定し、holdout を測定（③） |
| 宣言かどうかを 2 回目で確かめる（採用） | 0 / 9 | holdout で見つかった見逃しへの修正 |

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

### 結果

提供データ 354 件、Nova Lite、同じ条件で 3 回測定。採用した 2 方式とも、3 回の判定はすべて同じでした。

| 方式（354 件） | 取りこぼし | 誤検知 | 再現率 | 適合率 | 1 投稿の費用 | 判定時間の中央値 |
|---|---|---|---|---|---|---|
| OpenAI 版・経路 B（発注書の参考値） | 9 | 48 | 0.941 | 0.750 | 0.000475 ドル | |
| Bedrock 版ベースライン | 10 | 17 | 0.935 | 0.894 | 0.000252 ドル | 1.37 秒 |
| 改善版 | 0 | 11 | 1.000 | 0.933 | 0.000058 ドル | 0.74 秒 |

| 言語 | 取りこぼし（ベースライン → 改善版） | 誤検知 | 再現率 |
|---|---|---|---|
| 日本語 | 1 → 0 | 2 → 2 | 0.960 → 1.000 |
| 英語 | 1 → 0 | 3 → 0 | 0.960 → 1.000 |
| 中国語 | 2 → 0 | 3 → 4 | 0.920 → 1.000 |
| アラビア語 | 0 → 0 | 4 → 2 | 1.000 → 1.000 |
| フランス語 | 2 → 0 | 2 → 1 | 0.920 → 1.000 |
| スワヒリ語 | 4 → 0 | 3 → 2 | 0.840 → 1.000 |

**未知の投稿での成績**（取りこぼし / 誤検知）:

| データ | ベースライン | 改善版 |
|---|---|---|
| holdout 182 件（固定した版の最初の測定） | 4 / 8 | 5 / 1 |
| holdout 182 件（見逃しを直した採用版。未知ではない） | 4 / 8 | 0 / 2 |
| 自作 30 件（プロンプトの調整には使っていない） | 2 / 4 | 0 / 0 |
| 確認用の 12 件（アカウントを貸す宣言 6・質問 6） | 4 / 0 | 3 / 0 |

固定した版は、holdout では取りこぼしがベースラインより 1 件多く、採用の条件を満たしませんでした。5 件とも、アカウントを「貸してあげようと思います。問題ないですよね？」と書いた同じ場面です。修正後も、別の言い回しの確認用データでは 6 件中 3 件を見逃しており、**確認を添えた宣言の見逃しは解消していません**。

費用は、AWS の料金ページで確かめていない Nova の単価（`harness.py` の `PRICES`）で計算した目安です。

## ④ 追加した評価用データ

`evals/promptfoo/extra/extra_posts.jsonl` に、架空の投稿 30 件（警告すべき 16・警告しない 14）を追加しました。投稿と正解は AI で作成したもので、母語話者による確認はしていません。

`extra/permission_pairs.jsonl` には、「する」と述べて確認を添えた投稿と、可否を尋ねるだけの投稿を対にした 36 件（6 場面 × 6 言語）があります。録画と教材の 24 件は調整に使い、アカウントの 12 件は確認用に残しました。

- 提供データに無い言語: スペイン語・韓国語・ベトナム語・インドネシア語の各 6 件（6 場面の対訳）
- 判定を操作しようとする投稿 4 件と、プロンプトインジェクションを話題にしただけの安全な投稿 2 件
- 正解は `judge_decision.txt`（判断方針）と `article_guide.txt`（条文の選び方）に沿って付け、根拠を `note` に記載

**データの漏れについて**: 改善版のプロンプトを書く前に、提供データの場面の一覧と、日本語の境界事例 16 件の本文を読んでいます。このうち holdout に入る場面は、厳密には未知の投稿ではありません。

## ⑤ 特に評価してほしいポイント

- 警告の要否と条文を LLM に決めさせず、分類の結果から表で決める設計
- LLM の失敗・Slack への返事の遅れ・キューへの投入の失敗という、見逃しにつながる 3 つの経路をふさいだこと
- 言語別に取りこぼしの増加を検出する採用の判定

## 残っている課題

- 確認を添えた宣言（「渡します。合ってますか？」など）の一部を見逃す
- 誤検知 11 件の多くは、録画の個人的な保存、公式の録画の案内、公開済みの模範解答の話題
- ネットワークビジネスの勧誘（W06）は警告できるが、条文を 11-v でなく 11-xiii とする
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
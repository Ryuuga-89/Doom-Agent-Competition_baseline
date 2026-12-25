# ViZDoom Agent Lab

ViZDoom の 1 対 1 対戦で自作 AI エージェントを競わせる **Doom Agent Competition** の参加者配布用リポジトリです。学習・ローカル対戦・提出 ZIP 作成のためのコードと手順を提供します。

## Doom Agent Competition に参加する

開催期間の途中からの参加や、**最終評価のみの参加も可能**です。参加手順・日程・順位規則の詳細は **[大会ガイド（参加者向け）](docs/participant-guide.md)** を参照してください。

1. **参加登録する** — 公式 traQ チャンネル（[#team/Kaggle/competition/DAC-2026](https://q.trap.jp/channels/team/Kaggle/competition/DAC-2026)）の運営案内に掲載する参加登録フォームから登録します（締切：2027-01-09(土) 00:00 JST 未満）。登録後、traQ DM で個別提出フォルダ、別の DM で結果ページの認証情報が届きます。
2. **Agent を作って ZIP にまとめる** — [提出形式と ZIP の作り方](docs/competition.md) に沿って、最小の RandomAgent 例、Sample Factory モデル、または独自 Python Agent を ZIP に梱包します。
3. **提出して検証結果を確認する** — 個別提出フォルダに `.zip` を 1 つだけ置き、traQ DM で形式検証・動作検証の合格を確認します（最終 ZIP 締切：2027-01-09(土) 22:00 JST）。
4. **結果を確認する** — 公式 traQ チャンネルの速報に載る各回の結果ページリンクから閲覧します（結果の案内ページ：[https://dac.ryuuga.dev/](https://dac.ryuuga.dev/)）。

個別提出フォルダの URL や閲覧パスワードはチャンネルに載せないでください。個別相談は `ryuuga89` へ traQ DM で連絡してください。

## 学習・ローカル確認

- [大会ガイド（参加者向け）](docs/participant-guide.md) — 参加登録、JST 日程、2 段階検証、日次・最終評価、勝敗・順位規則
- [提出形式と ZIP の作り方](docs/competition.md) — 最小 RandomAgent ZIP、Sample Factory チェックポイント、独自 Python Agent、対戦条件
- [公開 Game I/O・行動仕様](docs/game-profiles.md) — 観測画像（160×120 RGB8）・測定値・行動フォーマット
- [Training Quickstart](training/README.md#quickstart) — 標準 `doom_duel` での学習（PPO / APPO・BC・BC→RL）と基本評価
- [評価 CLI・Python API](docs/evaluation.md) — 手元での AI 同士の対戦・[大会の正式条件](docs/evaluation.md#大会の正式条件で実行する)
- [Web Human Quickstart](web/README.md#quickstart) — ブラウザ操作による人間対 AI のローカル対戦

## セットアップ（Python 3.12 / uv）

`battle/` と `training/` は独立した uv プロジェクトです。リポジトリ直下では `uv sync` せず、使うディレクトリで実行してください。Human 戦のセットアップは [Web Human Quickstart](web/README.md#quickstart) を参照してください。

```bash
cd battle
uv sync --locked
uv run pytest
```

```bash
cd training
uv sync --locked
uv run pytest
```

詳細は [Battle README](battle/README.md) と [Training README](training/README.md) を参照してください。

## 開発・設計情報

- 設計・方針・開発ルール：[アーキテクチャ](docs/architecture.md) · [Training の方針](docs/training-guidelines.md) · [開発フロー](docs/agent-workflow.md) · [`AGENTS.md`](AGENTS.md)
- 各プロジェクト README：[Battle](battle/README.md) · [Training](training/README.md) · [Human](human/README.md) · [Ingress](ingress/README.md) · [Web Human](web/README.md)
- 主な仕様：[UDS プロトコル](docs/uds-protocol.md) · [Match Controller](docs/match-controller.md) · [Docker 隔離 Runtime](docs/docker-sandbox.md) · [MatchRuntime](docs/match-runtime.md) · [SF Agent Profile](docs/sf-agent-profile.md)

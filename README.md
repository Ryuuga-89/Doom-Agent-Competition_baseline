# ViZDoom Agent Lab

ViZDoom の 1 対 1 対戦で自作 AI エージェントを競わせる **Doom Agent Competition** の参加者配布用リポジトリです。学習・ローカル対戦・提出 ZIP 作成のためのコードと手順を提供します。

## Doom Agent Competition に参加する

開催期間の途中からの参加や、**最終評価のみの参加も可能**です。参加手順・日程・順位規則の詳細は **[大会ガイド（参加者向け）](docs/participant-guide.md)** を参照してください。

大会開始時に GitHub でこのリポジトリを公開し、整備完了時の `main` コミットを配布版として公式 traQ チャンネルで案内します。コードの利用範囲は [今回の大会への参加](LICENSE.md) です。

1. **参加登録する** — 公式 traQ チャンネル（[#team/Kaggle/competition/DAC-2026](https://q.trap.jp/channels/team/Kaggle/competition/DAC-2026)）の運営案内に掲載する参加登録フォームから登録します（締切：2027-01-09(土) 00:00 JST 未満）。登録後、traQ DM で個別提出フォルダ、別の DM で結果ページの認証情報が届きます。
2. **Agent を作って ZIP にまとめる** — [提出形式と ZIP の作り方](docs/competition.md) に沿って、最小の RandomAgent 例、Sample Factory モデル、または独自 Python Agent を ZIP に梱包します。
3. **提出して検証結果を確認する** — 個別提出フォルダに `.zip` を 1 つだけ置き、traQ DM で形式検証・動作検証の合格を確認します（最終 ZIP 締切：2027-01-09(土) 22:00 JST）。
4. **結果を確認する** — 公式 traQ チャンネルの速報に載る各回の結果ページリンクから閲覧します（結果の案内ページ：[https://dac.ryuuga.dev/](https://dac.ryuuga.dev/)）。

個別提出フォルダの URL や閲覧パスワードはチャンネルに載せないでください。個別相談は `ryuuga89` へ traQ DM で連絡してください。

## 学習・ローカル確認

- [公開 Game I/O・行動仕様](docs/game-profiles.md) — 観測画像（160×120 RGB8）・測定値・行動フォーマット
- [Training Quickstart](training/README.md#quickstart) — 標準 `doom_duel` での学習（PPO / APPO・BC・BC→RL）と基本評価
- [手元で提出 ZIP を対戦させる](docs/competition.md#手元で提出-zip-を対戦させる) · [評価 CLI・Python API](docs/evaluation.md)
- [Web Human Quickstart](web/README.md#quickstart) — ブラウザ操作による人間対 AI のローカル対戦

セットアップはリポジトリ直下で `uv sync` せず、使うディレクトリの README（[Battle](battle/README.md) · [Training](training/README.md) · [Web Human](web/README.md#quickstart)）に沿って Python 3.12 / uv で行ってください。

## 開発・設計情報

- 設計・開発フロー：[アーキテクチャ](docs/architecture.md) · [Training の方針](docs/training-guidelines.md) · [開発フロー](docs/agent-workflow.md) · [`AGENTS.md`](AGENTS.md)
- 各プロジェクト README：[Battle](battle/README.md) · [Training](training/README.md) · [Human](human/README.md) · [Ingress](ingress/README.md) · [Web Human](web/README.md)

# Issue #8 検証結果

2026-11-11、K12 Linux x86_64、Python 3.12、Docker、Sample Factory 2.1.1、
PyTorch 2.5.1+cpu、ViZDoom 1.3.2。main `f6cc870`を基点とする。
機械可読な実測値は開発側の `issue-8-results.json` に保存した。 [変換仕様・再実行手順](../sf-agent-profile.md)

## 実施した検証

| コマンド（各プロジェクトcwd） | 結果 |
|---|---|
| Training: `uv lock --check` / `uv sync --locked` | 成功。既存の依存とlockを維持 |
| Training: `uv run --locked pytest -q` | 38 passed |
| Training: dev依存のみの同期とpytest | 3 passed / 3 skipped、フル環境へ復帰済み |
| Battle: `uv run --locked pytest -q` | 236 passed / 17 skipped（専用コンテナ・素材が必要な既存テスト） |
| Training: `bash scripts/run_sf_reference.sh artifacts/issue8` | 元SFの2エンジンで固定操作64回×4 tic=256 tic。初期を含む両slot計130観測が完全一致 |
| Battle: `uv run --locked python scripts/validate_sf_agent.py --assets artifacts/scenario --output artifacts/issue8/docker-match.json` | SF checkpoint Agent vs Custom RandomAgent、8400 tic完走。不正Action `[0,0]` |

Action全12,096通りを元SFの`VizdoomEnv._convert_actions`と比較し、武器・左右・旋回を含め一致した。
ランダム画像10枚と測定値、死亡時health、負の武器/弾薬、上限clipを元Wrapper関数と比較した。
実SF環境比較でも元のWrapper出力と同じエンジンの生RGB/公開変数をAdapterへ与えて一致を確認した。
比較対象を変換層に限定しており、BattleとSFのエンジン軌跡を同一seedで一致させた実験ではない。
固定操作列は無操作、全方向、武器1–7、ATTACK/SPEED/USE、旋回両端・中間値を含む。

元SFの起動引数を捕捉するテストで、deathmatch・host人数・respawn関連・禁止操作・8400 ticを照合した。
デフォルトfps=35、training skip=4、evaluation skip=1、cfg/WADハッシュもテストした。
Adapterの反復は初期ticに基づき、4 ticの途中で死んでも早期再推論/RNNリセットをしない。

未学習RNNモデルをSFで生成し、state_dictを保存・再読込した。
5つの連続観測で元SFの正規化・actor-critic・最大確率Action・RNN状態が完全一致した。
これは学習済みモデルの性能試験ではない。既存の学習済みcheckpointは本タスクでは提供されていない。

## Docker実測

既存のIssue #7 Server/Custom RandomAgentイメージと、新規Training側checkpoint Agentイメージを使用。
Agentはそれぞれnetwork none、read-only rootfs、別UID/GID、専用UDSのみのread-only mount、
cap-drop ALL、no-new-privileges、CPU 1個相当、RAM 1 GiB、64 PIDs、swap追加不可。
Serverは従来どおり学習依存を持たない。

ゲーム進行18.34秒、Runtime全体21.623秒（この一試合の値であり一般的な速度保証ではない）。
両AgentとServerの終了コード0、workers/engines/IPC/コンテナ/一時ディレクトリの残存0。
frags/deathsは両者0。学習能力や戦闘品質の確認には使わない。
Custom Agentは既存イメージを変更せず参加し、共通公開I/Oが維持されることを確認した。

初回のイメージではOpenCVの`libgthread`不足を検出し、Agentイメージに`libglib2.0-0`を追加した。
元SFがread-only cwdへ設定を書こうとして終了したため、検証Runnerのcwdを専用tmpfsに変更し再実行で成功。
テストのUDS送信は作業sandboxでEPERMとなったが、通常権限での再実行で全て成功した。
これらの初回失敗を成功結果には含めていない。

## 未検証・互換性の限界

- 実際の学習済みモデルによる成績・長期安定性・他のモデル構造・GPU推論は未検証。
- Human Clientは未実装。両Game ProfileのAI側I/O一致と、Human Profile名を使うUDSテストを確認した。
  実際のHuman対戦は未検証。
- SFとBattleではseed/reset、player名、接続待機、時間制限の指定方法が異なる。
  初期画像や行動系列を含む完全なエンジン軌跡の一致は主張しない。
- respawnの起動設定は一致。保護の効果時間や死亡・復活の各ticを元SFと実測比較してはいない。
- fps=0の非同期SF、wide、HWC、他解像度、終端の黒画面/自動resetは対象外。
- Fast/Realtimeの厳密なpacing、異解像度の実Human対戦、並列Orchestratorは後続Issueの対象。
- 素材・モデル・生ログはリポジトリに含めない。
- 有料リソースの起動は行っていない。

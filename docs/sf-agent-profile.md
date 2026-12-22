# Sample Factory doom_duel Agent Profile

`sf-doom-duel@1.0.0`はTraining側の独立Agent実装である。
Battle Server/Orchestratorはこのコードをimportせず、モデルもロードしない。
`training/src/vizdoom_training/profiles/sf-doom-duel-1.0.0.json`が要求する公開Game I/Oを
INITで完全一致検証する。AI vs AIの両slotとHuman vs AIのAI側slot 0で同じProfileを使う。
Human 側の参加手順は[Web Human Quickstart](../web/README.md#quickstart)を参照。

## 照合元

既存lockの[Sample Factory 2.1.1 wheel](https://pypi.org/project/sample-factory/2.1.1/)を実際にimportして比較した。
`battle/scripts/fetch_ssl2.py`にwheel URL、SHA-256とcfg/WADのハッシュがある。
照合対象はwheel内の以下の実装。最新版からの推測ではない。

- `sf_examples/vizdoom/doom/doom_utils.py`: doom_duel、描画/Wrapper構成
- `doom/action_space.py`、`doom/doom_gym.py::_convert_actions`、`sample_factory/algo/utils/spaces/discretized.py`
- `doom/wrappers/additional_input.py::DoomAdditionalInput._parse_info`
- `sample_factory/envs/env_wrappers.py::ResizeWrapper`、`PixelFormatChwWrapper`
- `doom/multiplayer/doom_multiagent.py`、`doom_multiagent_wrapper.py`、`doom/doom_params.py`
- `sample_factory/enjoy.py`: モデル生成、normalization、RNN状態、Action抽出

## 観測変換

入力は公開RGB8 CHW 160×120。HWCへ転置し、OpenCV `INTER_NEAREST`で128×72に縮小、
CHWに戻す。切り抜きやアスペクト比補正、BGR変換はしない。出力は`uint8 (3,72,128)`、0–255。
SFと同じく画像や測定値のモデル用正規化はcheckpointの`normalize_obs`へ任せる。
公開の24測定値から`dead`を除いた23次元を以下の順で`float32`にする。

| index | 公開変数 | 変換 |
|---|---|---|
| 0 | selected_weapon | round(max(0, x)) |
| 1 | ammo（SELECTED_WEAPON_AMMO） | min(max(0, x) / 15, 5) |
| 2 | health | max(0, x) / 30 |
| 3 | armor | x / 30 |
| 4 | user2 | x / 10（FRAGCOUNTではない） |
| 5 | attack_ready | x |
| 6 | player_count | x / 5 |
| 7–14 | weapon0 … weapon7 | max(0, x) |
| 15–22 | ammo0 … ammo7 | min(max(0, x) / 15, 5) |

SFのBoxの上下限に対する一括clipは存在しないため追加しない。特権変数・敵座標・深度・labelsを
補完しない。自分の死亡はSFのepisode終了ではなく、RNNも死亡時にはリセットしない。

## Action変換

方策出力は`(3,3,8,2,2,2,21)`の7成分離散値。float/bool・範囲外・長さ違いは拒否する。

| 成分 | 意味 |
|---|---|
| 0 | 0=無操作、1=前、2=後 |
| 1 | 0=無操作、1=右、2=左（Battleの左右配列順と逆） |
| 2 | 0=武器変更なし、1–7=SELECT_WEAPON1–7 |
| 3/4/5 | 0/1=ATTACK / SPEED / USE |
| 6 | `-12.5 + 1.25 * x`をTURN_LEFT_RIGHT_DELTAへ。10が無旋回 |

Battleへは既存の`buttons=[前,後,左,右,attack,speed,use]`、`weapon`、`turn_delta`を送る。
SFは離散旋回値をそのまま実数に写す。この経路に連続Box Action用の追加倍率は掛からない。

## 時間・ルールの比較

| 項目 | 元SF 2.1.1 doom_duel | Battle標準Profile / Adapter |
|---|---|---|
| cfg / WAD | ssl2.cfg / ssl2.wad | 同一ハッシュ。WADをGitへ追加しない |
| render | 通常160×120、wide_aspect_ratio=false | AI 160×120、Humanのみ640×480 |
| 描画 | HUD/crosshair/weaponあり、decals/particlesなし | 同じ |
| ticrate | 35 | 35 |
| training frame skip | 4。内部では並行して1 ticずつ進行 | 公開K=1のままAgentがcheckpointのenv_frameskip分、旋回を含む全Actionを保持 |
| evaluation | eval_env_frameskip=1、訓練時skipに従いAction反復 | 同じ反復の意味。K変更は不要 |
| fps | enjoy既定35、fps=0で非同期モード | Fast/RealtimeはServer側の壁時計制御。SFの非同期モードは対応外 |
| deathmatch | host 2、bots 0 | 同じ |
| 時間制限 | timelimit=4分、episode_timeout=8400 | episode_timeout=8400、+timelimit 0で二重の制限を避ける |
| respawn | force=1、farthest=1、delay=2秒 | 同じ、delay=70 tic |
| respawn保護 | sv_respawnprotect=1（元SFコメントは2秒） | 同じフラグ。効果時間そのものの差分実測は未実施 |
| autoaim/crouch/jump/freelook/exit | 全て無効 | 同じ |
| connect timeout / 名前 | 4秒、AI0_host/AI1、colorset 0 | 10秒、P0/P1（既存Battle） |
| reset / seed | SF worker/vector/slot由来seed、初期化後new_episode | MatchConfigのseed、Battleの初期化。軌跡の完全一致は保証しない |
| reward / 特権info | shapingや座標等をTraining内で使用 | 公開許可項目のみ。rewardやTraining専用infoは送らない |
| 終了フレーム | SFは黒画面＋直前info、multiagentは自動reset | MATCH_ENDを送り終了。終端観測の互換性は対象外 |

## チェックポイントと隔離

`sf_policy.CheckpointPolicy`はSFの`config.json`とcheckpointの`model` state_dictをCPUでロードする。
SFのVizdoomEncoder、actor-critic、観測正規化、RNN状態更新を使う。既定はSFと同様にActionを
確率的に抽出し、`--deterministic`で最大確率Actionを選ぶ。設定がdoom_duel/CHW/128×72/
非wide以外なら拒否する。モデル構造や欠損キーの暗黙修正はしない。

checkpointは運用者が準備した信頼できるものだけを対象とする。
AgentはGame Profileの名前から観測を推測せず、同梱した要求I/OとINITの完全一致を確認する。
UDSプロトコルの小さなクライアントをTraining内に実装し、Battle内部へのimportも依存も持たない。
Custom Agentは従来のGame I/Oのまま利用できる。
SF/PyTorch/W&BはTrainingのlockからAgentイメージにのみ入る。W&Bへの通信・初期化は行わない。

大会用 `sf-doom-duel-competition@1.0.0` は `env_frameskip=4` のcheckpointを使う。期限超過で観測が省略された後は、次に受信した観測で方策を実行する。RNN状態は受信した観測による推論時に更新する。 [大会仕様](competition.md)

MatchRuntime は `VIZDOOM_PREPARE_SOCKET` を渡す。SF Agent は `PREPARE 1` を受け取ってからモデルと方策をロードし、成功時に `READY 1`、初期化エラー時に `FAILED 1` を返す。`START 1` を受け取った後に Game I/O v1 に接続し、試合終了まで準備制御接続を保持する。準備と開始の期限は MatchRuntime が管理する。環境変数のない従来の評価経路では、ロード後に直接 Game I/O に接続する。 [準備制御の仕様](match-runtime.md#参加者の準備制御)

Dockerの既定ビルドコンテキストは`.dockerignore`でソース・lock・明示したモデル2ファイルに絞る。外部モデルを使う場合は、同じ2ファイルを格納したディレクトリを読み取り元として指定する。
モデル・cfg/WAD・ログをGitへコミットしない。SF wheelには元々シナリオが含まれるため、
このAgentイメージはローカル検証用とし、イメージ/WADの公開再配布条件は別途確認が必要。
既存素材のライセンス上の注意は[Battle README](../battle/README.md)に従う。

## 再実行

リポジトリ直下で[Worktreeの入出力](agent-workflow.md#worktreeの入出力)を設定してから実行する。共有モデルを収めたディレクトリを指定する。モデルのビルドにはDocker BuildKitを使う。

```bash
cd training
uv sync --locked
uv run --locked pytest -q
model_dir="$INPUT_DIR/training/model"
docker build --build-context "model=$model_dir" --target checkpoint-agent \
  -f docker/Dockerfile -t vizdoom-sf-checkpoint:issue8 .
bash scripts/run_sf_reference.sh "$RUN_DIR/sf-reference"
# 次の対戦実行には新しいRUN_DIRを用意する
cd ../battle
uv sync --locked
docker build --target runtime -f docker/Dockerfile -t vizdoom-battle:issue7 .
docker build --target random-agent -f docker/Dockerfile -t vizdoom-random-agent:issue7 .
uv run --locked python scripts/validate_sf_agent.py \
  --assets "$ASSET_DIR" --output "$RUN_DIR/docker-match.json"
```

未学習の検証用モデルを作る場合は、Training環境で`uv run --locked python scripts/make_sf_fixture.py "$RUN_DIR/model"`を実行し、`model_dir="$RUN_DIR/model"`を指定する。`--build-context`を省略した従来のビルドは`training/model/`を参照する。

隔離条件は既存Runtimeの検証を維持する。SF用の検証ではRAMを1 GiB、PID上限を64、
試合の壁時計期限を240秒に設定する。権限・network none・専用UDSのみのmountは同じ。
SFを使わずAdapterだけ試す場合はruntime targetをビルドし、Agentの`--random`を指定できる。
実測と限界は[検証記録](validation/issue-8-sf.md)を参照。

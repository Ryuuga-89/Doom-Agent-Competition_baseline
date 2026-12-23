# Game Profile・MatchConfig・公開I/O（v1）

この文書はGame Profile、MatchConfig、公開I/O v1の設定モデル、検証規則、接続要求との互換性判定を定義する。
通信プロトコルは[UDS仕様](uds-protocol.md)、Engineへの設定適用と進行は[Match Controller](match-controller.md)、速度制御は[pacing仕様](pacing.md)、Sample Factory向けAdapterは[SF Agent Profile](sf-agent-profile.md)を参照。

## 1つのProfileで確定する内容

`GameProfile`はIDと意味的バージョン（例：`1.0.0`）で識別する。
`STANDARD_PROFILES.resolve(id, version)`で完全一致する定義を取得し、
`profile.io_for(slot)`でそのプレイヤーの公開契約を導出する。
別のGame I/O IDを利用者に選ばせる設定は存在しない。
slotは参加者の席を指定するもので、I/Oを自由に選び直すためのものではない。

| 内容 | 確定する情報 |
|---|---|
| シナリオ | ViZDoom 1.3.2、ssl2.cfg / ssl2.wadのファイル名とSHA-256、map01 |
| ゲームルール | deathmatch、35 tics/秒、8400 tics制限、frag limit 0（制限なし）、自動respawn、70 ticsのrespawn遅延、spawn保護・遠方spawn、autoaim/crouch/jump/freelook/exitの可否 |
| 実行 | fast / realtime、Decision Interval K=1（毎ticの観測・意思決定・新規行動更新） |
| プレイヤー | slot・AI/Human、個別の描画解像度とHUD/crosshair/weapon/decals/particles |
| 公開Observation | 描画と同じ解像度のRGB8_CHW画像、自分の状態と公開試合情報24項目の型・値域 |
| 公開Action | ボタンの順序、整数0/1、同時押し禁止組、旋回量・武器選択の値域 |

固定cfgを基礎とし、Profileに明記したルール・描画・時間設定を優先する。
`rules.episode_timeout` は1〜1,073,741,823 tic。ViZDoom 1.3.2 は開始時刻に0を設定すると1を使い、符号なし32-bitで終了ticを計算する。終了ticを2³⁰以下に制限して、Engineの符号付き32-bitの時計に起動処理や復活予定時刻の計算に使う余裕を確保する。
`verify_scenario_assets(profile, directory)`で実ファイルを検証する。素材の配置先は実行環境が決めるが、内容はProfileのハッシュで固定する。
Engine側への設定適用は[Match Controller](match-controller.md)が担当する。
外部WADは本リポジトリに同梱しない。取得方法は[同期PoCの記録](validation/issue-3-sync.md)を参照。

登録時は同一ID/versionの重複を拒否し、未知ID・未知version・`latest`を暗黙に解決しない。
登録済みモデルは入れ子を含め不変とし、試合設定による上書きを禁止する。
Profileの内容を変更する際はversionを更新する。新規Profileの登録は信頼されたサーバー設定の変更として行い、Agentから受け取ったJSONを登録しない。
現行v1の素材・解像度・公開変数・Action名の許可リストは限定されている。未対応の設定を暗黙に受理しない。

## AI同士とHumanとの対戦で共通のAI契約

| Profile ID @ version | pacing | slot 0 | slot 1 |
|---|---|---|---|
| `duel-ai-vs-ai@1.0.0` | fast | AI、160×120 | AI、160×120 |
| `duel-human-vs-ai@1.0.0` | realtime | AI、160×120 | Human、640×480 |
| `duel-ai-vs-human@1.0.0` | realtime | Human、640×480 | AI、160×120 |
| `duel-human-vs-human@1.0.0` | realtime | Human、640×480 | Human、640×480 |

上表の全Profileで、AIが使うslotの`GameIO`は完全に等しい。
既存の`duel-human-vs-ai@1.0.0`は従来どおりHumanがslot 1。
Humanがslot 0に入る新しいProfileは独立Human Agentを起動するMatchRuntimeで使う。
GameIOには35 tics/秒、K=1、Observation/Actionの仕様とI/O versionを含める。
壁時計のpacingはProfileの実行設定であり、AIのデータの形やゲーム内の意思決定間隔を変えない。
Agentは相手の種類を判定してAdapterを切り替える必要がない。
上表の全slotはK=1で、人間も毎tic新しい操作を反映できる。
realtimeでの更新目標は35回/秒。Human操作と入力・描画の検証はWeb Humanの資料を参照。 [Web Human Agent](web-human-agent.md) · [Issue #51 品質監査](validation/issue-51-web-human-audit.md)
標準Profile 1.0.0は固定定義であり、内容を変更する際はversionを更新する。

`competition-ai-vs-ai@1.0.0` はK=4。行動期限の超過で観測が省略された場合、Agentが受け取る観測のtic差は4の正の倍数になる。 [大会仕様](competition.md) · [UDSプロトコル](uds-protocol.md)

`AgentRequirements`はAgent ProfileのID/versionと、必要とする`GameIO`の宣言だけを持つ。
Agentの画像縮小・正規化・フレームスタック・モデル形式・重み・推論コード等は持たない。
例として、160×120からSample Factory用の128×72へ変換する処理はAgentイメージ内に置く。
ServerはAgent要求と提供するGameIOを比較し、一致しなければ接続を拒否する。
部分一致・暗黙のリサイズ・並べ替え・不足情報の補完はしない。
GameIOのfingerprintは正規化したJSON全体のSHA-256であり、Agent内部実装や強さの検証ではない。

## 試合生成と接続時の検証

[Worktreeの入出力](agent-workflow.md#worktreeの入出力)に従って`ASSET_DIR`を設定し、リポジトリ直下から`cd battle`する。

```python
from os import environ
from pathlib import Path
from vizdoom_battle.match_config import MatchConfig, resolve_match, validate_connection
from vizdoom_battle.profiles import AgentRequirements, verify_scenario_assets

match = MatchConfig.model_validate_json(
    Path("../docs/examples/match-duel-human-vs-ai.json").read_text()
)
profile = resolve_match(match)  # 必須：既知ID/version、席と参加者の種類を起動前に検証
verify_scenario_assets(profile, Path(environ["ASSET_DIR"]))
agent = AgentRequirements.model_validate_json(
    Path("../docs/examples/agent-requirements.json").read_text()
)
io = validate_connection(match, 0, agent)  # 確定した契約とAgent要求を接続時に再照合
```

`MatchConfig`に属するものは試合ID、ProfileのID/version参照、32-bit unsigned seed、
参加者と準備済みイメージ、記録設定、SandboxPolicyのID/version参照のみ。
seedや相手のイメージをGameProfileへ混入させず、pacing/K/解像度/I/Oの上書きをMatchConfigへ混入させない。
AI参加者はイメージ参照必須、Human参加者にAgentイメージは指定できない。
記録先は相対パスで、`..`による上位参照や絶対パスは拒否する。
イメージの存在・解決、SandboxPolicyの実体・適用、記録先の実ファイルアクセスは実行基盤側（[Docker隔離Runtime](docker-sandbox.md)・[評価API](evaluation.md)）で確認する。なお、イメージ署名の検証は実装していない。

JSON読み込みでは型・キー・長さ・値域を検証し、`resolve_match()`では参照先と参加者構成を検証する。
起動前には両方を行うこと。接続時の`validate_connection()`もこれらを再確認する。
boolと整数の混同、文字列から数値への暗黙変換、非有限数、不正なversion、未知フィールドを拒否する。

## 公開ObservationとRefereeの境界

公開スナップショットは次の3フィールドのみ。

| フィールド | 型・内容 |
|---|---|
| `tic` | 0以上の整数。ゲーム内時刻 |
| `image` | RGB8_CHWの生bytes。長さは`3 × width × height`。画像の縮小・正規化はしない |
| `measurements` | Profileで許可した自分の状態と公開試合情報のみ。標準では下表の24項目 |

| 名前 | 型 | 値域 | 元のViZDoom変数 |
|---|---|---|---|
| health | int | -1,000,000〜200 | HEALTH |
| armor | int | 0〜200 | ARMOR |
| ammo | int | -1〜10,000 | SELECTED_WEAPON_AMMO |
| dead | bool | false / true | DEAD（元値は0/1） |
| selected_weapon | int | -1〜9 | SELECTED_WEAPON |
| user2 | int | -2³¹〜2³¹-1 | USER2（固定ssl2のマップ用変数、下記参照） |
| attack_ready | int | 0〜1 | ATTACK_READY（生の0/1） |
| player_count | int | 1〜16 | PLAYER_COUNT（公開参加人数） |
| weapon0〜weapon7 | int（各8項目） | 0〜2³¹-1 | WEAPON0〜WEAPON7（自分の武器slot別保有数） |
| ammo0〜ammo7 | int（各8項目） | 0〜2³¹-1 | AMMO0〜AMMO7（自分の武器slot別弾薬） |

healthの負値を許すのは、[同期検証](validation/issue-3-sync.md)で初期状態に`-999900`を観測したため。生存状態や値を偽って補正しない。
ammoの`-1`は武器未確定時の値として[ViZDoom 1.3.2の公式実装](https://github.com/Farama-Foundation/ViZDoom/blob/1.3.2/src/vizdoom/src/viz_game.cpp)に定義されている。
selected_weaponの未確定値`-1`もそのまま保持する。武器・弾薬の値をSF向けにclampしない。
USER2は一般にはACS（Doomのマップ用スクリプト）のグローバル整数変数で、常に「自分のキル数」とは限らない。
ハッシュ固定のssl2.wad（16個の格納項目）にはBEHAVIOR/SCRIPTS/LOADACSがなく、USER2へ特権情報を書き込むマップ用スクリプトも含まれないことを確認した。
現在はSF参照元が読む値を生のまま公開する。別WADへ拡張する際はUSER2の意味と公開可否を再確認する。
任意のUSER変数、WEAPON8/9・AMMO8/9、相手の状態、座標、depth、labelsは許可しない。

[SF v2.1.1のDoomAdditionalInput._parse_info()](https://github.com/alex-petrenko/sample-factory/blob/v2.1.1/sf_examples/vizdoom/doom/wrappers/additional_input.py)が読む元変数は、
SELECTED_WEAPON / SELECTED_WEAPON_AMMO / HEALTH / ARMOR / USER2 / ATTACK_READY / PLAYER_COUNTの7個と、
WEAPON0..7の8個、AMMO0..7の8個で計23個。公開名`ammo`がSELECTED_WEAPON_AMMOに対応し、
これら23個に既存の`dead`を加えた24項目を配信する。全てssl2.cfgのavailable_game_variablesに存在する。
SFの23次元ベクトルそのもの、正規化、上限処理、画像変換はServerで生成せず、Agent Adapter側に置く。
単体テストで23元変数が欠損なく投影され、弾薬700や負のUSER2等が変形されないことを確認する。
`RefereeFrame`は位置・敵情報・depth・labels等を内部に保持できるが、送信型ではない。
`project_observation()`は上記の許可リストだけを新規構築し、Referee全体をシリアライズしない。
ViZDoomがfloatで返す整数値は、有限かつ整数値であることを確認して公開intへ変換する。
これはエンジンと公開型の対応であり、Agent固有の前処理ではない。
公開結果は元の辞書と共有しない。型・長さ・キー・値域に異常があればObservationを拒否する。
公開schemaへのposition/depth/labels等の追加も拒否する。

このローカルAPIの`bytes`はJSONの文字列やbase64を意味しない。
バイナリのフレーミング、画像送信、UDSメッセージの形式は[UDSプロトコル仕様](uds-protocol.md)で定義している。

## Actionと安全なNo-op

標準Actionの入力は次の辞書。`buttons`はこの順序の7成分。

```json
{"buttons": [1, 0, 0, 0, 1, 1, 0], "turn_delta": -15.0, "weapon": 7}
```

- 順序：move_forward、move_backward、move_left、move_right、attack、speed、use。
- buttonsは整数0/1のみ。bool・float・文字列を代用しない。
- 前後同時、左右同時は禁止。移動＋攻撃＋speed等の組合せは許可。
- turn_deltaは有限のnumberで-15〜15（度/tic）。weaponは整数0〜7、0は切替なし、1〜7は対応する武器選択。
- 生存中、同じ非ゼロのweaponを保持すると、選択は押下時の1回だけ発行される。死亡中の選択は保留せず、復活後の最初の入力処理でそのticのweaponが非ゼロなら1回発行する。0なら復活時の武器を維持する。切替アニメーションが完了するまで、観測の`selected_weapon`には切替前の武器が現れることがある。
- 欠損・余分なキー、配列長、型、範囲、NaN/Inf、禁止同時押しを検証する。

`validate_action(io.action, payload)`は`ActionResult`を返す。
不正なら`accepted=False`と理由を返し、**全成分**を`buttons=[0]*7, turn_delta=0.0, weapon=0`へ置き換える。
正常な一部成分だけを残したり、範囲内へ丸めたりしない。不正Actionを実行していないことを呼び出し元が判別できる。
No-opは入力なしを意味し、物理的な慣性・既存の発射・ゲーム進行まで停止するという意味ではない。
Engineへのボタン設定は[Match Controller](match-controller.md)のWorkerで実装している。

## 公開スキーマと例の保守

- [Game Profile schema](schemas/game-profile.schema.json) / [GameIO schema](schemas/game-io.schema.json)
- [MatchConfig schema](schemas/match-config.schema.json) / [Agent要求 schema](schemas/agent-requirements.schema.json)
- [標準Action payload schema](schemas/duel-action-v1.schema.json)：配列長・値域・禁止同時押しまで記述
- [AI同士Profile](examples/duel-ai-vs-ai-1.0.0.json) / [Human参加Profile](examples/duel-human-vs-ai-1.0.0.json)
- [AI同士](examples/match-duel-ai-vs-ai.json) / [Human slot 1](examples/match-duel-human-vs-ai.json) / [Human slot 0](examples/match-duel-ai-vs-human.json) / [Human同士](examples/match-duel-human-vs-human.json)のMatchConfig
- [両Profileに共通で使えるAIの要求](examples/agent-requirements.json)

これらは実装から生成する。`cd battle`で:

```bash
uv run --locked python scripts/export_contracts.py          # 生成
uv run --locked python scripts/export_contracts.py --check  # 差分検出（ローカル検証で実行）
uv run --locked pytest
```

JSON SchemaはDraft 2020-12。標準バリデータでもスキーマと設定例をテストする。
フィールド間の整合性（例：席の一意性、整数範囲の順序、Registry参照、Agent要求との一致）は
モデル・解決関数でも検証する。構造スキーマだけの成功を接続許可とみなさない。
Battleの実行依存にPydantic、開発用依存にjsonschemaを使用する。Trainingの学習用ライブラリには依存しない。

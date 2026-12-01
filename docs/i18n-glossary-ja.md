# Japanese pack — terminology glossary

Working glossary for the ja-JP UI. **Data names** (monsters, skills, items) are not
listed here: they are generated from the game's own Japanese text
(`scripts/gen_names_ja.py` → `dashboard/locales/ja/data.json`), so they cannot
drift from what players see in game. This file covers the vocabulary *we*
chose for the interface and the reasoning behind it.

Sources, in priority order:

1. **The game's own text** — HunterPie's `ja-jp.xml` (MIT, mirrored from the
   game strings) for monsters and skills; the results-screen names for awards
   come from the game at capture time.
2. **[kiranico /ja](https://mhwilds.kiranico.com/ja)** — cross-check for
   monsters, weapon classes, skills and items. Verified: its monster names are
   identical to `ja-jp.xml` (リオレイア, リオレウス, 護竜リオレウス, …). It has
   **no page for the 30 quest-end awards** (its "awards" are 勲章 guild-card
   medals, a different system), which is why those need a native reviewer.
3. **The reviewer** — final say on UI sentence wording.

## Core vocabulary

| English | 日本語 | Notes |
| --- | --- | --- |
| hunt / run | ハント | the unit of data; never 狩猟 for the noun in UI |
| hunt (verb) | 狩る | only in prose |
| quest | クエスト | as in game |
| hunter | ハンター | player character |
| party | パーティ | 4-hunter group |
| supporter | サポート | CPU companions; club in-game term |
| hunter rank | ハンターランク | not ハンターランク（HR）in tight cells |
| clear rate | クリア率 | |
| cleared / failed | クリア / 失敗 | |
| cart | 力尽き | count → 力尽き回数 |
| damage | ダメージ | |
| damage share | ダメージシェア | |
| DPS | DPS | left Latin, never 毎秒ダメージ |
| HP | HP | |
| uptime | 維持時間 | buffs/debuffs |
| time in danger | 危険時間 | survival tab |
| enrage | 怒り状態 | as in game |
| ailment | 状態異常 | |
| weak point | 弱点 | |
| highlight / award | 褒賞 | game calls the results-screen list 褒賞; "ハイライト" is the tab name only |
| weapon | 武器 | |
| weapon class | 武器種 | |
| build / weapon variant | ビルド | gear-fingerprint grouping |
| gear | 装備 | |
| stars | ★ | keep the glyph, no word |
| crown | 冠 | 金冠 / 銀冠 / 最小冠 |
| monster | モンスター | |

## Weapon classes (mirrors `locales/ja/names.json`)

大剣 · 片手剣 · 双剣 · 太刀 · ハンマー · 狩猟笛 · ランス · ガンランス ·
スラッシュアックス · チャージアックス · 操虫棍 · 弓 · ヘビィボウガン ·
ライトボウガン

## Style rules

- Politeness: plain UI register (`です・ます` only in explanatory hints, not in
  labels or buttons). Buttons are noun/short verb forms: 閉じる, 追加, 保存.
- No trailing period on labels, buttons, table headers or chart ticks.
- Numbers: `Intl` with `ja-JP`; dates as `YYYY/MM/DD`.
- Parenthetical clarifications use full-width parentheses （…）, but keep them
  short — prefer a line of hint text over a long parenthetical.
- Keep `{n}`/`{hunts}`-style placeholders byte-identical and in a position
  that reads naturally.
- Do not translate: player names, weapon model names ("Onyx Choros"), file
  paths, `$HUNT_EXPORTS`, brands (HunterPie, REFramework, HuntDumper, Nexus,
  GitHub), units already in Latin (DPS, HP, HR).

## Open questions for the reviewer

1. **Quest awards** — confirm the in-game Japanese names for the 30 results-screen
   awards (Support All-Star, Perfect Counters, Clasher, …). The app currently
   stores whatever the game wrote at capture time, so a Japanese game produces
   Japanese awards; the hand-written table only covers English-captured history.
2. **褒賞 vs ハイライト** — is 褒賞 right for the per-hunt list, with ハイライト
   reserved for the tab name?
3. **力尽き** vs 乙 — 力尽き is official; confirm it fits a stats column.

## Quest awards — names needed

The 30 results-screen awards are captured in the language the game was running
in, so a Japanese game already produces Japanese names for new hunts, while
hunts recorded on an English game keep English names. The checked-in table
(`dashboard/locales/ja/data.json`, `awards` and `award_descriptions`) uses the
game's quest-results wording from the native review
([`native-review-2026-11-30.csv`](native-review-2026-11-30.csv)). To correct one,
replace **all 30 at once** (never partially), update `award_descriptions` too,
and re-run `python scripts/gen_names_ja.py`:

| id | English (captured) | 日本語（ゲーム内表記） | 説明（ゲーム内表記） |
| --- | --- | --- | --- |
| 0 | Support All-Star | 助太刀の達人 | 仲間への強化・回復回数 |
| 1 | Ailment Master | 状態異常の達人 | モンスターへの 状態異常・罠発動回数 |
| 2 | Dizzy Pro | ふらふら | モンスターを気絶させた回数 |
| 3 | Target Destroyer | ねらい上手 | 部位破壊数 |
| 4 | Established Hunter | ベテランハンター | メインターゲットの 大型モンスターに与えたダメージ |
| 5 | Master Mounter | 乗り名人 | 乗り成功数 |
| 6 | Treasure Hunter | お宝ハンター | レア回収数 |
| 7 | Field Researcher | 痕跡コレクター | 痕跡回収数 |
| 8 | Slinger Sniper | スリンガー使い | スリンガー発射回数 |
| 9 | Survival Expert | 自然の知恵 | 環境生物・植物 活用回数 |
| 10 | Tool Specialist | 特殊装具使い | 特殊装具の使用時間 |
| 11 | BBQ King | 肉焼きマスター | 肉焼き回数 |
| 12 | Master Angler | 釣り名人 | 釣り成功数 |
| 13 | Beast Master | いきもの係り | 環境生物捕獲数 |
| 14 | Stealth Hunter | 隠れ上手 | 隠れ成功数 |
| 15 | Gathering Maniac | 採集マニア | 採集回数 |
| 16 | Item Addict | アイテム大好き | アイテム使用数 |
| 17 | Obsessed Observer | 観察マニア | フォトモードで記録した回数 |
| 18 | Hit 'Em Where It Hurts! | 狙い討ち | 傷口への集中弱点攻撃を成功させた回数 |
| 19 | Beautiful Bombardier | 芸術点ボマー | 大タル爆弾を転がしてモンスターに当てた回数 |
| 20 | Social Butterfly | お話好き | コミュニケーションをとった回数 |
| 21 | Small Game Monster Hunter | 小型モンスターハンター | 小型モンスターの討伐数 |
| 22 | Slinger Savant | スリンガーの探究者 | スリンガー弾で、モンスターの 弱点属性を突いたり特殊な反応を 発生させたりした回数 |
| 23 | Seikret Sidestep | セクレトステップ | セクレト回避をした回数 |
| 24 | Perfect Counters | ジャストな反撃 | 相殺に成功した回数 |
| 25 | Glide Master | グライドマスター | セクレトで滑空した時間 |
| 26 | Dual Wielder | 二刀流 | セクレトの武器鞄で 武器を変更し狩猟に臨んだ回数 |
| 27 | Assassination | アサシネイション | 奇襲攻撃に成功した回数 |
| 28 | Weak Point | ウィークポイント | 弱点への特殊攻撃に成功した回数 |
| 29 | Clasher | 激突 | 鍔迫り合いを発生させた回数 |

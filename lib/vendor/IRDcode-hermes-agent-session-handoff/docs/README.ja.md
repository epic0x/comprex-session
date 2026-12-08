# hermes-agent-session-handoff

[![tests](https://github.com/IRDcode/hermes-agent-session-handoff/actions/workflows/tests.yml/badge.svg)](https://github.com/IRDcode/hermes-agent-session-handoff/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](../LICENSE)
[![python: 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/)

<p align="right">
  <a href="../README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.es.md">Español</a> ·
  <a href="README.fa.md">فارسی</a>
</p>

[Hermes Agent](https://github.com/NousResearch/hermes-agent) のための**長時間セッションの引き継ぎ**ツールです。
チャットがセッションを終わらせるトークン上限に近づいたとき、実際の距離を測り、
セッション全体をディスクに書き出し、新しいチャットで続けます。
その新しいチャットは、何かを始める前に**親チャットの記録を最後まで読みます**。

Hermes はセッションが満杯になるとその場で圧縮します。会話は要約に置き換えられ、
情報の落ちたチャットで作業が続きます。気づくきっかけは大抵、
二時間前に決めたことをモデルが聞き直してくることです。
このツールはそうなる前に作業を移し、以前の圧縮が既に取り除いた内容も取り戻します。

Python スクリプト 2 本、プラグイン 1 つ、依存関係なし。

---

## インストール

Python 3.8 以上と Hermes Agent が必要です。それだけです。

```bash
git clone https://github.com/IRDcode/hermes-agent-session-handoff
cd hermes-agent-session-handoff
python install.py --dry-run     # まず全ての変更点を確認
python install.py
```

その後 **Hermes を再起動してください**。プラグインはプロセスごとに一度しか探索されないため、
既に開いているチャットでは監視は有効になりません。何を測っているかの確認：

```bash
python install.py --check
```

すべて削除：

```bash
python install.py --uninstall
```

`<hermes home>/handoffs/` のエクスポートはそのまま残ります。あなたのデータですから。
`config.yaml` は `hermes config set` 経由で編集し、YAML を手書きすることはありません。

## インストールされるもの

| パス | 内容 |
|---|---|
| `<hermes home>/skills/productivity/long-session-handoff/` | モデルが従う手順とスクリプト 3 本 |
| `<hermes home>/plugins/session-weight-watch/` | 検出器 — `pre_llm_call` フック 1 つ |
| `<hermes home>/runtime/session-weight-watch.json` | 再通知抑制の状態と学習したトークン差分 |
| `<hermes home>/handoffs/` | エクスポートと、親子を結ぶ `chains.json` |

`config.yaml` に増えるのは 1 行だけ：`plugins.enabled` への `session-weight-watch` 追加です。
他は何も触りません。特に**圧縮設定は変更しません**。
このツールは上限に達する前に引き継ぐもので、上限に達したときの挙動は変えません。

## デフォルトとの違い

| | 素の Hermes | 導入後 |
|---|---|---|
| セッションが満杯になったとき | 圧縮が走り、会話が要約に置き換わる | その手前で早めに引き継ぎを提案される |
| 次のチャットが知っていること | 要約が捉えた分だけ（既に見失っていたエージェントが書いたもの） | 親自身の記録。全文を読み、件数で検証済み |
| 既に落ちた文脈 | `state.db` に保管されるが誰も読み戻さない | `05-dropped-context.md` に復元 |
| 実際どれだけ埋まっているか | チャット単位では示されない | `session_weight.py` が正確な壁に対してトークンを表示 |
| 後から続きを見つける | セッション一覧をスクロール | `chains.json` に親・子・移行時の重さ・読み込み検証済みかを記録 |

## 測定

```bash
python "$HERMES_HOME/skills/productivity/long-session-handoff/scripts/session_weight.py"
```

```
WINDOW
  context window   1,000,000   (source context_length_cache.yaml)
  threshold        0.50 configured -> 0.50 effective
  compression      enabled

WALL -- the token count past which this session stops growing
  500,000 tokens, then Hermes COMPACTS IN PLACE

NOW
  live rows        251   (archived on disk: 1)
  context          227,037 / 500,000  [#####.....] 45%
  token source     provider (usage delta)
  active time      1.6h   (elapsed span 1.8h, idle included)

VERDICT  STAY HERE  (below gate (45% < 62%))
```

入力のすべてに出典が付くので、数字が間違っていれば黙って通り過ぎずに見えます。
Hermes 自身のログと照合済み：ウィンドウ 1,000,000 と閾値 0.50 で 500,000 になり、
Hermes が実際に記録したのは `~501,079 tokens >= 500,000 threshold` でした。

### 意外な 2 つの下限

```
圧縮の発火     ウィンドウ × 閾値      （64,000 トークンで下限打ち）
プロバイダ拒否  ウィンドウ − 出力予約   （圧縮を無効にした場合）
```

**512,000 未満のウィンドウは 75% で発火**します。設定した 50% ではありません。
つまり 200,000 のウィンドウは 150,000 で圧縮されます。64,000 のウィンドウは 85% で発火します。
64,000 の下限がウィンドウ全体と等しくなり、決して到達できないからです。
`session_weight.py` は両方を再現し、`--json` で全入力を返します。

## 発火条件

| シグナル | 閾値 |
|---|---|
| 文脈 / 壁 | 62% 以上で 1 票、85% 以上で引き継ぎ、95% 以上は二度聞かずに動く |
| ライブ行数（`active = 1`） | 400 超 |
| ツール呼び出し | 250 以上 |
| 実作業時間 | 4 時間超 |

**壁の 62% 未満では、他が何であれ提案しません。** 行数・ツール呼び出し・時間は
文脈圧力の代理指標でしかなく、文脈を直接測れなかったツールのために発明されたものです。
ここでは測れるので、文脈自身が「移るべき」と言った後に、緊急度だけを判断します。

この線引きは推測ではありません。ゲート導入前の検出器の実発火 21 件を再採点すると、
6 件が壁の 40% 未満でした。最悪の例は **1,685 行・実作業 5.2 時間で、
ライブ文脈は 500,000 の壁のうち 157,759 — 32%** です。
ここで移行すれば、支払い済みの余裕 34 万トークンを捨てることになります。

提案は昇格帯ごとに最大 1 回（ライブ行 +200、または壁の 1/10 を跨いだとき）、
15 分の下限付き。サブエージェント、cron 実行、委譲された子では決して発火しません。

## このツール自身が出して直した測定バグ 3 件

測定するツールが、自分が間違っていたことについて正直であるべきなので、率直に書きます。

**1. 文脈ではなく行数を数えていた。** Hermes は削除ではなく保管します。
圧縮された発話は `active = 0, compacted = 1` として `state.db` に残ります。
実セッションでの計測では、総行数はライブ集合の **2〜4 倍**
（最悪例：ディスク上 3,389 行に対しライブ 832 行）。総数を数えることが誤報の原因でした。
文脈は `active = 1` だけです。

**2. 経過時間を作業時間として採点していた。** 夜通し開いたままのチャットは
**15.98 時間** の幅を報告し、そのうち 14.43 時間は 1 つの空白 — 実作業は **1.55 時間**。
作業時間は 10 分未満の間隔の合計です。

**3. 圧縮マーカーを部分一致で数えていた。** `content LIKE '%CONTEXT COMPACTION%'` は、
誰かがそれを grep した瞬間にエージェント自身のツール出力に一致します。
実データベースでの計測：ある文字列を引用したファイルを読んだだけで
**35 件のツール行** が該当し、一度も圧縮されていないセッションが 3 回と数えられました。
現在は保管行から構造的に数えています。

**そして完全には解けないもの：** chars/4 の見積りは単独では **約 28% 低い**。
ツールスキーマが毎リクエストに乗るのに、データベースにもメッセージ一覧にも存在しないからです。
実測ではプロバイダ報告 **297,239** トークンに対し見積りは **214,715**（0.72 倍）。
対策は 2 ターン間の `sessions.input_tokens / api_call_count` の差分を取ること
— これはプロバイダ自身の正確な値です — そしてセッションごとの差分を学習します。
学習には 2 ターン必要で、最初のターンは意図的に保守的です。

## 引き継ぎ本体

```
測る  ->  尋ねる  ->  書き出す  ->  続きのチャットを作る  ->  そこが親を読む
```

1 コマンドで全部やります：

```bash
python "$SKILL_DIR/scripts/handoff.py" <parent_session_id> \
    --brief ".hermes/handoff/my-project-continuation-2.md" \
    --task "次にやる具体的な項目"
```

エクスポートは 5 ファイル：ユーザー発言の原文（重複除去済み）、実質的なアシスタント発言、
ツール出力を切り詰めた全文記録、件数のインデックス、そして
— セッションが一度でも圧縮されていれば — 圧縮が取り除いた発話をディスクから復元したもの。

続きのチャットは作成後、**無人で先読み**されます。エクスポートを読み、
インデックスと一致する件数を報告しなければなりません。一致しなければ読みは不完全で、
引き継ぎは未完了です。この読みは誰も待っていないセッションで起きるので、
移行の最も高い部分があなたの実時間を消費しません。

その後、子は親にちなんで命名され、親のモデル・プロバイダ・エンドポイント・反復予算が
その行に固定され、系統が記録されます。`--task` を付ければ、自分で作業を続けます。

`--dry-run` は全手順を表示し、何も変更しません。

## 何もインストールしなくても知る価値のある Hermes の挙動 4 つ

以下はすべて実測で、推測ではありません。

**`hermes sessions rename` はゼロ幅非接合子（ZWNJ）を削除します。**
タイトルのサニタイザが U+200B–U+200F を除去し、そこに ZWNJ が含まれます。
ペルシア語・アラビア語・ウルドゥー語では文字レベルの要素です。
`تست‌های انتقال` にリネームすると `تستهای انتقال` と保存されます。
自分のプロジェクト名の綴り間違いです。`sessions.title` を直接書けば保持されます。

**`hermes chat` の `-m` は永続化しません。** そのプロセスにだけ効き、
保存された `sessions.model` は設定のデフォルトが解決した値のままです。
行を書いて固定し、読み戻して確認します。

**`--max-turns N` は行の `max_iterations = N` を固定します。**
25 は「読んで報告する」には適切ですが、その後は本作業を永久に飢えさせます。
先読み後に書き換えてください。

**`parent_session_id` はセッションを一覧から消します。** その列は実装詳細の子
（サブエージェント実行、圧縮の継続）を示し、Hermes の一覧クエリはそれらを除外します。
実測：その列を持つ行のうち **52 件中 51 件** が `hermes sessions list` に見えませんでした。
そのため引き継ぎの系統は `model_config._handoff_from` と `chains.json` に記録します。

## 互換性

**Hermes のバージョン。** ここには Hermes にパッチを当てたり包んだりするものはありません。
文書化された `pre_llm_call` フックの契約、セッションストア自身のスキーマ、
そして Hermes 自身が探索してキャッシュしたウィンドウを読みます。
正確な数値が必要な箇所は、断言ではなく証拠から取ります：

1. ウィンドウは `context_length_cache.yaml` — Hermes があなたのエンドポイントを探って測った値。
2. 圧縮閾値は Hermes 自身の算術であなたの `config.yaml` から再計算（下限 2 つを含む）。
3. トークン数は import 可能なら Hermes 自身の見積り器を優先し、
   さらにプロバイダ報告の `prompt_tokens` をあらゆる見積りより優先します。

レポートは出典をすべて明示するので、ずれは黙って進まず目に見えます。

**OS。** 純 Python、依存なし、コンパイル部分なし。パスは `pathlib` を通し、
`HERMES_HOME` と `--profile` はどこでも尊重され、sqlite URI はパーセントエンコードされます
（`#` を含むホームディレクトリは素朴な書き方を静かに壊します）。
各エントリポイントは自分のストリームに UTF-8 を強制するので、
旧来の Windows コンソールが成功したエクスポートを traceback に変えることはありません。

自分のマシンで検証：

```bash
python tests/test_session_weight.py    # 算術、ゲート、3 つの罠
python tests/test_handoff.py           # エクスポート、命名、プラグインフック、チェーン記録
python tests/test_compat.py            # 構文の下限、エントリポイント、他の Python
```

`test_compat.py` はマシン上の他の Python をすべて見つけ、それぞれで上記 2 つを再実行します。

全体像は [HOW-IT-WORKS.md](HOW-IT-WORKS.md)、不調の切り分けは [TROUBLESHOOTING.md](TROUBLESHOOTING.md)、貢献のルールは [../CONTRIBUTING.md](../CONTRIBUTING.md) にあります。

## 弱いモデルでも動きます

この手順はフロンティアモデルを前提としません。正確でなければならない部分すべて
— 壁の測定、記録の書き出し、続きの命名、モデルの固定、チェーンの記録 — は
出力を印字するスクリプトが行い、モデルの判断に依存しません。
モデルの仕事は、許可を求め、エクスポートを読み、件数を報告することです。

続きの名前は親タイトルの言語に従うので、チェーンはその文字体系のまま読めます：

```
Refactor auth          ->  Refactor auth (cont. 2)
ログイン改修              ->  ログイン改修（続き 2）
重构登录流程              ->  重构登录流程（续 2）
ربات ثبت‌نام            ->  ربات ثبت‌نام — ادامه ۲
تحليل البيانات          ->  تحليل البيانات (الجزء ٢)
```

## 制限

- 圧縮の算術は Hermes 0.20.x を写したもので、そのログ出力と照合済みです。
  将来のリリースで変わる可能性があります。気づく手がかりは、報告されるウィンドウの出典です。
- プロバイダを基準にしたトークン数は、差分の学習にセッション内 2 ターンを要します。
  それまで見積りは約 28% 低く、ツールは留まる方向に寄ります。
- トークン見積りは画像を Hermes と同じ固定単価で扱います。
- 引き継ぎは新セッションを開くので、プロンプトキャッシュは冷えた状態から始まります。
  壁に近いセッションでは良い取引ですが、コストではあります。
- 先読みはあなた自身のモデルの無人 1 ターンを消費します。
  `--no-kickoff` はそれをちょうど 1 ターンに抑えます。
- Windows の Python 3.11 と 3.14 で実測済み。CI では Linux・macOS・Windows（Python 3.8、3.11、3.13）で 3 つのスイートをすべて実行し、Linux と Windows で実際のインストール/アンインストールも回しています。

## Claude Code 版

同じ考えを最初に Claude Code 向けに作ったものが
[**claude-code-session-handoff**](https://github.com/IRDcode/claude-code-session-handoff)
にあります。そちらは `autoCompactWindow` がモデル上限に静かに丸められる設定の罠も診断します
（百万トークン設定のセッションが 167,000 で圧縮される、というものです）。

**ここにある Hermes 版のほうが優れています。** Hermes は圧縮した発話を破棄せず保管するので、
この移植版は既に失われた文脈を復元でき（`05-dropped-context.md`）、
プロバイダ自身のトークン数をセッションストアから読み、
shell フックではなく本物のプラグインフックから発火します。

## 貢献

バグ報告を歓迎します。特に「自分の環境では数字が違う」というもの —
`session_weight.py --session-id <id> --json` の出力を添えてください。
Hermes のリリースが算術を動かした場合、その報告が最速で直します。

PR を出す前に 3 つのスイートを実行してください —— 完全なチェックリストは [CONTRIBUTING.md](../CONTRIBUTING.md) にあります。

## セキュリティ

[`SECURITY.md`](../SECURITY.md) に、何を読み、何を書き、ネットワークへ何を送るか（何も送りません）
を明記しています。セッションファイルに触れるものを入れる前に一読の価値があります。

## ライセンスとクレジット

MIT — [LICENSE](../LICENSE) を参照。商用を含め、自由に使用・改変・再配布できます。
唯一の条件は、著作権表示とライセンス本文が一緒に付いて回ることです。
fork したコピーも出自を示し続けます。

作者 [IRDkiya](https://github.com/IRDcode)。Nous Research とは無関係です。
Hermes Agent は彼らのプロジェクトです。

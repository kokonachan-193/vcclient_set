# KANON Knowledge Acquisition System（KAS）設計書
## KAS-3.68：識別子照合・出典追跡・メタデータ補完システム

- 文書バージョン：1.0
- 対象リポジトリ：`Team-Suiu/kanonn-AI`
- 対象ブランチ：`main`
- 対象領域：`research/kanon`
- 前提フェーズ：KAS-3.67 完了
- 実装言語：Python 3.12+
- 主な実行環境：Windows 11 / PowerShell / CMD
- ステータス：実装着手前の設計仕様

---

## 1. 目的

KAS-3.68では、書誌プロフィールと全文候補の間で識別子が一致しない原因を、再現可能な方法で調査し、元データに存在する識別子を出典情報とともに安全に補完できる仕組みを実装する。

現在の観測値は次のとおり。

| 項目 | 件数 |
|---|---:|
| 書誌プロフィール | 10 |
| 全文候補 | 213 |
| 全文候補のDOI形式 | 144 |
| 全文候補のOpenAlex ID形式 | 50 |
| 全文候補のarXiv ID形式 | 19 |
| KAS-3.67完全一致 | 0 |

この結果だけでは、KAS-3.67の不具合とは断定できない。書誌プロフィールと全文候補が異なる検索実行・異なる研究集合から作成されている可能性がある。また、識別子が異なるフィールドに格納されている、表記が異なる、片方のデータに識別子が欠落している可能性もある。

本機能は、これらの原因を切り分け、**明示的な識別子による照合だけ**を行う。タイトル類似度、著者名の曖昧な一致、推測による同一論文判定は行わない。

## 2. 設計原則

1. **完全一致優先**：DOI、OpenAlex Work ID、arXiv IDなどの明示的な識別子だけを照合に使う。
2. **推測禁止**：タイトル、要約、著者名、発行年だけで自動的に同一文献と判定しない。
3. **原本不変**：入力JSONL・入力レポート・既存レビュー結果を上書きしない。
4. **出典追跡**：補完した値ごとに、元ファイル、元レコード、フィールド名、取得元プロバイダー、値のハッシュを記録する。
5. **人間の確認**：自動処理は候補提示まで。照合確定や訂正採用は人間のレビューを必要とする。
6. **権利審査と分離**：識別子照合成功は、取得許可・利用許諾・学習許可を意味しない。
7. **オフライン優先**：基本処理はローカルファイルのみで完結させる。外部通信を暗黙に行わない。
8. **再現性**：入力ハッシュ、処理バージョン、設定、出力ハッシュを保存する。
9. **保守的な失敗**：入力破損、ハッシュ不一致、識別子衝突などがあれば処理を止めるか、未確定として隔離する。
10. **Windows互換**：ハッシュは実際に保存されたUTF-8バイト列に対して計算し、改行コード変換による不一致を防ぐ。

## 3. 対象範囲

### 3.1 実装対象

- 識別子フィールドの棚卸し
- 識別子の種類判定と安全な正規化
- プロフィールと全文候補の識別子集合比較
- 一致・複数一致・不一致・不正形式の分類
- 元レコードの出典情報を保持した識別子証拠台帳
- 人間確認用CSVの生成
- レビュー結果の検証と適用
- 入力・出力のSHA-256監査
- CLI、単体テスト、README、KAS設計書の更新

### 3.2 対象外

- タイトル類似度による自動照合
- 著者名だけによる自動照合
- DOIや論文ページへの自動アクセス
- PDF・HTML本文のダウンロード
- robots.txtや利用規約の確認を省略した取得
- ライセンスや著作権の自動承認
- 個人情報・機微情報の審査を自動で完了扱いにすること
- 学習用コーパスへの自動投入
- モデルの学習開始
- 既存のプロフィール・候補レコードの書き換え

## 4. 入出力

### 4.1 入力

最低限、次の入力を受け取る。

| 入力 | 用途 |
|---|---|
| `bibliographic-profiles.jsonl` | KAS-3.64が生成した書誌プロフィール |
| `bibliographic-profile-report.json` | プロフィールの件数・ハッシュ検証 |
| `fulltext-candidates.jsonl` | KAS-3.9等が生成した全文候補 |
| `fulltext-discovery-report.json` | 全文候補の件数・ハッシュ検証 |
| 元のProviderメタデータJSONL | OpenAlex、Crossref、arXiv等の原レコード |
| 元のDiscovery実行レポート | 実行ID、Provider、検索条件、取得日時等の来歴 |

元Providerメタデータは任意入力とする。ただし、識別子補完を行うモードでは、対応する原レコードとそのハッシュ・来歴が必須。

### 4.2 出力

出力ディレクトリ例：

```text
data/
└── identifier-reconciliation/
    ├── identifier-audit-report.json
    ├── identifier-observations.jsonl
    ├── identifier-match-matrix.jsonl
    ├── identifier-evidence-ledger.jsonl
    ├── identifier-review.csv
    ├── identifier-review-template-report.json
    ├── identifier-reconciliation-manifest.json
    └── rejected-identifiers.jsonl
```

各ファイルの役割：

- `identifier-audit-report.json`：入力の件数、識別子種類別件数、欠損・不正形式の件数。
- `identifier-observations.jsonl`：入力から抽出した識別子の観測記録。
- `identifier-match-matrix.jsonl`：プロフィールと全文候補の照合結果。
- `identifier-evidence-ledger.jsonl`：元Providerレコードまで遡れる識別子証拠。
- `identifier-review.csv`：人間が照合候補を確認するためのCSV。
- `identifier-review-template-report.json`：レビューCSVの入力ハッシュとテンプレート情報。
- `identifier-reconciliation-manifest.json`：すべての入力・出力のハッシュ、件数、処理条件。
- `rejected-identifiers.jsonl`：不正・曖昧・危険な形式の識別子と除外理由。

## 5. 識別子モデル

### 5.1 対応する識別子

初期実装では以下を扱う。

| 種類 | 例 | 正規化方針 |
|---|---|---|
| DOI | `10.1234/example.1` | DOI URL・`doi:`接頭辞を除去し、小文字化 |
| OpenAlex Work ID | `https://openalex.org/W1234567890` | URL形式・裸のIDを同一の`openalex:W...`形式にする |
| arXiv ID | `2301.01234`、`2301.01234v2` | URL形式を除去し、バージョンを保持したIDと基底IDを別々に扱う |
| Crossref DOI | DOI | DOIとして統一 |
| Provider内部ID | ProviderごとのID | `provider:<provider>:<id>`として名前空間を分離 |

### 5.2 正規化の注意

- DOIは大文字小文字を区別しないため、小文字化して比較する。
- DOI URLのホスト表記を除去する。`http`と`https`の差は無視する。
- DOIの末尾にある句読点を無条件に削除しない。正当なDOI文字列に含まれる可能性があるため、入力形式を検査してから扱う。
- OpenAlex IDは`W`の大文字小文字を正規化し、ID形式を検証する。
- arXivはバージョン付きIDとバージョンなしIDを区別して保存する。バージョンなしIDとの一致は「同一論文系列の可能性」として別分類し、完全一致と同じ扱いにしない。
- URLのクエリ文字列・フラグメントを識別子として採用しない。
- URLから識別子を抽出した場合、元URLと抽出ルールを必ず保存する。
- 不明なProvider IDをDOIやOpenAlex IDに変換しない。

### 5.3 識別子レコード形式

```json
{
  "format": "kanon-identifier-observation-v1",
  "identifier_type": "doi",
  "normalized_value": "10.1234/example.1",
  "raw_value": "https://doi.org/10.1234/Example.1",
  "source_file": "openalex-works.jsonl",
  "source_record_index": 12,
  "source_record_identity": "https://openalex.org/W1234567890",
  "source_provider": "openalex",
  "source_field": "doi",
  "extraction_method": "direct_field",
  "source_record_sha256": "<sha256>",
  "confidence": "explicit",
  "review_status": "unreviewed"
}
```

`confidence`は識別子の由来を表すもので、論文同一性の確定を意味しない。

## 6. 照合アルゴリズム

### 6.1 処理フロー

```text
入力ファイル
   |
   v
ファイル存在・形式・SHA-256・件数検証
   |
   v
プロフィール／全文候補／Provider原レコード読込
   |
   v
識別子フィールド棚卸し
   |
   v
識別子抽出・種類判定・正規化
   |
   v
識別子観測台帳作成
   |
   v
名前空間付き完全一致照合
   |
   +--> 完全一致1件
   |
   +--> 複数候補一致
   |
   +--> arXiv基底IDのみ一致
   |
   +--> 不一致
   |
   v
照合マトリクス・証拠台帳・レビューCSV生成
   |
   v
監査レポート・Manifest生成
   |
   v
人間による確認
   |
   v
レビュー結果検証・別ファイルに保存
```

### 6.2 照合キー

内部キーは必ず名前空間を含める。

```text
doi:10.1234/example.1
openalex:W1234567890
arxiv:2301.01234v2
arxiv_base:2301.01234
provider:crossref:<provider-specific-id>
```

異なる種類のID文字列が偶然一致しても照合しない。

### 6.3 照合ステータス

| ステータス | 意味 | 自動確定 |
|---|---|---|
| `exact_match` | 同一種類・同一正規化IDが一致 | しない |
| `multiple_exact_matches` | 同一IDが複数候補に存在 | しない |
| `arxiv_version_family_match` | arXiv基底IDのみ一致 | しない |
| `identifier_conflict` | 同じレコードに相互矛盾する識別子がある | しない |
| `no_identifier_match` | 一致なし | しない |
| `invalid_identifier` | 書式不正・解析不能 | しない |
| `insufficient_provenance` | 元レコードまで追跡できない | しない |

完全一致であっても、最終的な同一文献判定は人間が行う。

## 7. 元メタデータからの識別子補完

### 7.1 補完の考え方

プロフィールや全文候補に識別子がない場合、元Providerメタデータの同一レコードから識別子を抽出し、証拠として追加する。

補完は次の条件をすべて満たす場合に限る。

1. 入力レコードの出典ファイルが特定できる。
2. 元レコードのSHA-256を検証できる。
3. 元レコードとプロフィール／全文候補の関係が、既存の明示的なProvider IDやDiscovery由来情報で追跡できる。
4. 抽出元フィールド名と抽出方法を記録できる。
5. Providerをまたぐ曖昧なタイトル一致を使用しない。

### 7.2 補完してよい例

- OpenAlex Workレコードの`id`、`doi`、`ids`に存在する識別子を、同じOpenAlex Work IDを持つ候補に証拠として関連付ける。
- CrossrefレコードのDOIを、元のCrossrefレコードIDと取得実行情報を保持したまま候補に関連付ける。
- arXivレコードのIDを、同じarXiv IDが明記された全文候補に関連付ける。

### 7.3 補完してはいけない例

- タイトルが似ているから同じ文献だと判断する。
- 日本語タイトルと英語タイトルの翻訳一致だけで同一視する。
- 著者名・発行年が一致するだけでIDを移す。
- Provider AのレコードからProvider Bのレコードへ、根拠なしに識別子を伝播させる。
- 補完された識別子を原本JSONLへ書き戻す。

### 7.4 補完値の属性

補完された値は、元の値と区別して次の属性を付ける。

```json
{
  "identifier_type": "doi",
  "normalized_value": "10.1234/example.1",
  "value_origin": "provider_metadata",
  "source_provider": "crossref",
  "source_file": "crossref-works.jsonl",
  "source_record_index": 8,
  "source_record_sha256": "<sha256>",
  "source_field": "DOI",
  "linked_by": "explicit_provider_record_identity",
  "human_confirmation_required": true,
  "review_status": "unreviewed"
}
```

## 8. 人間レビュー

### 8.1 CSV列

`identifier-review.csv`には最低限以下を含める。

- `review_id`
- `profile_candidate_id`
- `profile_identity`
- `fulltext_candidate_id`
- `fulltext_work_identity`
- `identifier_type`
- `normalized_identifier`
- `profile_source`
- `candidate_source`
- `match_status`
- `evidence_source_file`
- `evidence_source_record`
- `decision`
- `reviewer`
- `reviewed_on`
- `evidence_url`
- `notes`

### 8.2 決定値

- `confirm_same_work`
- `reject_match`
- `hold`
- `request_more_evidence`

### 8.3 必須検証

- 決定がある場合、`reviewer`とISO日付`reviewed_on`を必須にする。
- `confirm_same_work`には根拠となる証拠URLまたはローカル証拠レコード参照を必須にする。
- `request_more_evidence`は追加調査対象として残し、確定扱いにしない。
- 未編集テンプレート行はスキップする。
- decisionが空欄なのにレビュー項目だけ入力されている場合はエラーにする。
- CSVの対象IDと入力Manifestが一致しない場合は適用を拒否する。
- レビュー結果は別JSONLへ保存し、元ファイルを変更しない。

## 9. CLI仕様

CLI名：

```text
kanon-reconcile-identifiers
```

モジュール実行：

```bat
python -m kanon.identifier_reconciliation
```

### 9.1 監査・照合

```bat
python -m kanon.identifier_reconciliation ^
  --profile-report data\japanese-bibliographic-profile\bibliographic-profile-report.json ^
  --candidates data\fulltext-discovery\fulltext-candidates.jsonl ^
  --discovery-report data\fulltext-discovery\fulltext-discovery-report.json ^
  --out data\identifier-reconciliation
```

### 9.2 Provider原メタデータを含める場合

```bat
python -m kanon.identifier_reconciliation ^
  --profile-report data\japanese-bibliographic-profile\bibliographic-profile-report.json ^
  --candidates data\fulltext-discovery\fulltext-candidates.jsonl ^
  --discovery-report data\fulltext-discovery\fulltext-discovery-report.json ^
  --provider-metadata data\openalex-ja\openalex-works.jsonl ^
  --provider-metadata data\openalex-en\openalex-works.jsonl ^
  --provider-metadata data\crossref-ja\crossref-works.jsonl ^
  --provider-metadata data\crossref-en\crossref-works.jsonl ^
  --out data\identifier-reconciliation
```

### 9.3 レビュー適用

```bat
python -m kanon.identifier_reconciliation apply ^
  --manifest data\identifier-reconciliation\identifier-reconciliation-manifest.json ^
  --reviews data\identifier-reconciliation\identifier-review.csv ^
  --out data\identifier-reconciliation-reviewed
```

実際のサブコマンド構成は既存CLI設計に合わせてよいが、監査とレビュー適用は明確に分離する。

### 9.4 実行オプション

- `--strict`：不正な入力や来歴欠損があれば非ゼロ終了。
- `--max-records`：テスト・小規模検証用の上限。
- `--provider-metadata`：複数指定可能。
- `--out`：出力先。
- `--force`：既存出力の上書きではなく、明示的な新規出力ディレクトリを要求する設計を優先する。既存ファイルを黙って上書きしない。

外部通信を行うオプションは実装しない。

## 10. データ検証と監査

### 10.1 入力検証

- JSONレポートのformat/versionを検証。
- レポートに記録されたファイル名・SHA-256・レコード数を実ファイルと照合。
- JSONL各行がJSON objectであることを確認。
- 必須IDの重複・欠落を集計。
- 元レコード参照が存在するか確認。
- Provider名・ファイル名・レコード番号の対応を検証。
- 不正データを黙って破棄しない。理由付きで隔離または処理を停止する。

### 10.2 ハッシュ

Windowsの改行変換対策として、ファイルを保存する際は次の方式を必須とする。

```python
raw = jsonl_text.encode("utf-8")
output_path.write_bytes(raw)
sha256 = hashlib.sha256(output_path.read_bytes()).hexdigest()
```

`write_text()`後に、メモリ上の文字列からハッシュを計算してはならない。必ず実際に保存されたバイト列のハッシュを使う。

### 10.3 Manifest

Manifestには次を保存する。

- schema/version
- 実行日時（UTC ISO 8601）
- アプリケーションバージョンまたはGit commit
- CLI引数
- 入力ファイルの相対パス、サイズ、SHA-256、件数
- 出力ファイルの相対パス、サイズ、SHA-256、件数
- 識別子種類別件数
- 完全一致・複数一致・不一致・不正形式の件数
- Provider別観測数
- 人間レビュー件数
- `fetch_authorized_count`
- `training_eligible_count`

常に以下を明記する。

```json
{
  "network_accessed": false,
  "fetch_authorized": false,
  "training_eligible": false,
  "rights_review_status": "pending",
  "privacy_review_status": "pending"
}
```

## 11. セキュリティ・権利・プライバシー

- 公開メタデータであっても、本文利用権限があるとはみなさない。
- DOIやOpenAlex IDが一致しても、全文ダウンロードを許可しない。
- 論文本文の取得には既存のKAS-3.11等の取得ゲートと権利審査を必須とする。
- 個人情報・機微情報のレビューは別工程で行う。
- 出典不明データは学習対象にしない。
- APIキー、認証情報、Cookieをログや出力へ記録しない。
- 外部サイトへのアクセス、認証回避、ペイウォール回避、CAPTCHA回避を行わない。
- レート制限・利用規約・robots.txtの確認を省略しない。なお本機能自体はネットワークアクセスを行わない。

## 12. テスト計画

### 12.1 正規化テスト

- DOI裸形式と`https://doi.org/`形式の一致
- DOIの大文字小文字差
- DOIの不正形式
- OpenAlex裸IDとURL形式の一致
- 不正なOpenAlex ID
- arXivバージョン付きIDの一致
- arXiv基底IDとバージョン付きIDが完全一致扱いにならないこと
- Provider名前空間が異なるIDを誤一致させないこと

### 12.2 照合テスト

- 完全一致1件
- 同じ識別子が複数候補にあるケース
- 一致なし
- 複数種類の識別子が矛盾するケース
- 識別子欠落
- 原レコード来歴が欠落
- 同じタイトルでも識別子が異なるケースは一致しないこと
- タイトルが異なっていても明示的IDが一致した場合は候補提示にとどまること

### 12.3 補完テスト

- 同じOpenAlex Work IDを持つ原レコードからの補完
- 同じCrossref DOIレコードからの補完
- 同じarXiv IDを持つ原レコードからの補完
- 元レコードSHA不一致で停止すること
- 来歴がない識別子を補完しないこと
- Provider間で根拠なく識別子を伝播しないこと
- 原本ファイルが変更されないこと

### 12.4 レビュー・監査テスト

- 未編集CSVを正常にスキップ
- decisionなしで他のレビュー欄だけ入力した場合はエラー
- reviewer/date/evidence不足の確定を拒否
- Manifestと異なるレビューCSVを拒否
- 出力ハッシュが保存済みバイト列と一致
- Windows CRLF/LF環境でハッシュが安定
- 既存ファイルを暗黙に上書きしない
- ネットワークアクセスを行わない

### 12.5 品質基準

- 既存テストをすべて維持する。
- 新規テストを追加する。
- `python -m pytest -q`で全体テストを実行する。
- テスト数・結果を実測値で報告する。未実行なら未実行と明記する。

## 13. 実装ファイル案

```text
research/
├── kanon/
│   ├── identifier_reconciliation.py
│   ├── identifier_normalization.py
│   └── identifier_evidence.py
├── tests/
│   ├── test_identifier_normalization.py
│   ├── test_identifier_reconciliation.py
│   └── test_identifier_evidence.py
└── pyproject.toml
```

責務：

- `identifier_normalization.py`：識別子種類判定、正規化、形式検証。
- `identifier_evidence.py`：元Providerレコードからの証拠抽出、出典追跡、ハッシュ検証。
- `identifier_reconciliation.py`：CLI、入力検証、照合、レビューCSV、Manifest生成。

既存の`bibliographic_fulltext_matrix.py`や`bibliographic_match_worklist.py`の共通処理を再利用してよい。ただし既存仕様を壊す変更や、既存の安全ゲートを迂回する変更は禁止する。

## 14. 既存KASとの接続

| 既存機能 | KAS-3.68との関係 |
|---|---|
| KAS-3.45 Knowledge Graph | 明示的なOpenAlex ID・DOI参照の証拠元 |
| KAS-3.47 OpenAlex enrichment | OpenAlex ID、DOI、Provider metadata |
| KAS-3.50 Discovery audit | Discoveryレコードの真正性検証 |
| KAS-3.51 Discovery registry | 候補ID・Provider来歴 |
| KAS-3.53 Metadata review | 書誌情報の人手確認状態 |
| KAS-3.54 Metadata consistency | Provider間のメタデータ差異 |
| KAS-3.55 Metadata resolution | 人手によるメタデータ差異の解決 |
| KAS-3.56〜3.62 DOI evidence | DOIとProvider観測情報 |
| KAS-3.63 Japanese discovery plan | 日本語優先の探索来歴 |
| KAS-3.64 Bibliographic profile | 書誌プロフィール |
| KAS-3.65 Human bibliographic review | 文献種別・本文言語等の人手確認 |
| KAS-3.66 Bibliographic fulltext matrix | 既存の完全一致マトリクス |
| KAS-3.67 Bibliographic match worklist | 完全一致候補のレビュー作業票 |

KAS-3.68はこれらのデータを統合するが、既存のレビュー承認を勝手に作り直したり、権利審査を代替したりしない。

## 15. 完了条件

次のすべてを満たしたときKAS-3.68を完了とする。

- [ ] 識別子種類別の監査レポートを生成できる。
- [ ] DOI/OpenAlex/arXivの正規化がテストで保証される。
- [ ] 完全一致とarXiv系列一致を明確に区別できる。
- [ ] Provider原レコードから識別子を補完する場合、出典・ハッシュ・フィールドを追跡できる。
- [ ] タイトル類似度を照合に使わない。
- [ ] 人間レビュー用CSVを生成・検証・適用できる。
- [ ] 原本JSONLを変更しない。
- [ ] Windowsで出力ハッシュが一致する。
- [ ] ネットワークアクセスがない。
- [ ] `fetch_authorized_count=0`を維持する。
- [ ] `training_eligible_count=0`を維持する。
- [ ] READMEとKAS設計書が更新される。
- [ ] 全テストが実行され、結果が記録される。

## 16. 実装担当AIへの作業指示

以下の順序で実装すること。

1. まずリポジトリの現在の`main`を確認し、KAS-3.64〜3.67の実装・CLI・テスト・README・設計書を読む。
2. `fulltext-candidates.jsonl`、`bibliographic-profiles.jsonl`、元Providerメタデータの実際のスキーマを確認する。設計書の想定フィールドをそのまま信じて実装しない。
3. 現在の0件照合を再現する診断テストまたはfixtureを作る。
4. 識別子正規化モジュールを先に実装し、単体テストを追加する。
5. 次に識別子監査と照合マトリクスを実装する。
6. 元Providerレコードと候補を結ぶ既存の明示的なID・来歴が存在する場合だけ、識別子証拠を補完する。
7. 来歴のない値、タイトルから推測した値、曖昧な値は補完しない。
8. 人間レビューCSVとレビュー適用処理を実装する。
9. SHA-256、件数、入力・出力Manifestを検証する。
10. CLIを`research/pyproject.toml`へ登録し、READMEとKAS設計書を更新する。
11. 既存テストを壊さず、新規テストを含めて全テストを実行する。
12. GitHubへ小さな単位でコミットし、各ファイルの更新前に最新SHAを取得する。
13. 実装報告には、変更ファイル、コミット、テスト実測結果、未解決事項、ユーザー側で実行するコマンドを記載する。

### 絶対禁止事項

- テスト未実行なのに成功と報告すること。
- 実在しないコミットIDを報告すること。
- タイトル類似度で自動的に同一論文と判定すること。
- 元データの出典やハッシュを捨てること。
- 権利・プライバシー審査を自動承認すること。
- 識別子一致を理由に本文取得や学習を許可すること。
- 既存のKAS安全ゲートを削除・弱体化すること。

---

## 17. 現時点の実測結果

ユーザー環境で確認された値：

```text
profiles=10
candidates=213
matched=0
pairs=0
ambiguous=0
unmatched=213
```

プロフィールの識別子：

- OpenAlex ID：1件
- DOI：9件

全文候補：

- DOI形式：144件
- OpenAlex ID形式：50件
- arXiv形式：19件

この集計は識別子フィールドの形式別件数であり、プロフィール側との重複数や文献の実数を示すものではない。KAS-3.68の最初の成果物は、実データの全フィールドを走査した識別子観測台帳と、照合ゼロの原因を説明できる監査レポートである。

**最終目標は照合件数を無理に増やすことではない。根拠のある文献関係だけを発見し、すべての判断を出典まで遡れる状態にすることである。**

---

## 18. 実装メモ（v3.68.0）

設計書からの具体化・判断点を記録する。

### 18.1 リポジトリ状況

- 本実装は `kokonachan-193/vcclient_set` の `research/` 配下に自己完結パッケージとして置いた。
- このリポジトリにはKAS-3.64〜3.67の実装・実データが存在しないため、入力スキーマは確認できていない。抽出は「既知の識別子フィールド名」「`ids`系コンテナ」「`doi:`/`openalex:`/`arxiv:` 接頭辞」「doi.org/openalex.org/arxiv.org のURL」に限定し、実データ固有のフィールドは `--identifier-field <type>=<dotted.path>` で明示宣言する方式とした。
- 実データで初回実行し、`identifier-audit-report.json` の `field_inventory` を確認してから宣言フィールドを決めること。

### 18.2 識別子抽出の範囲

- `referenced_works`、`related_works`、`reference`、`relation` 等の関係フィールドは**他の文献**の識別子なので照合に使わない。
- `primary_location.landing_page_url` 等の入れ子フィールドは棚卸しのみ行い、照合には使わない（`location_scanned_for_matching=false` として報告）。
- 識別子を持たない一般フィールドの裸の値（例：`identifier: "10.1234/x"`）は照合に使わない。必要なら `--identifier-field` で宣言する。
- arXivのDOI（`10.48550/arXiv.*`）はDOIとして扱い、arXiv IDへ変換しない。

### 18.3 補完と来歴

- Provider原レコードは、そのProvider自身の識別子（OpenAlex=`id`、Crossref=`DOI`、arXiv=`id`）で索引する。
- 補完は、対象レコード自身が元々持つ識別子とProvider原レコードの識別子が完全一致した場合だけ行う。補完した値を使って別のProviderレコードを連鎖的に引くことはしない。
- Provider原ファイルは `--provider-report` に記録されたSHA-256と一致した場合だけ `verified_by_report` になる。未検証ファイル由来の補完値だけで成立した組は `insufficient_provenance` とし、`--strict` では処理を停止する。
- レコード単位のハッシュは、行末の `\r\n`/`\n` を除いた行バイト列のSHA-256。CRLFとLFで同じ値になる。
- Providerは `<provider>=<path>` で明示するのが原則。ファイル名・親フォルダ名が `openalex`/`crossref`/`arxiv` で始まる場合のみ推定し、警告に記録する。

### 18.4 レポート照合

- 入力レポートの形式が未確定のため、レポート内で `.jsonl` を指すエントリを探し、同じオブジェクト内のSHA-256と件数を照合する（`output_path`+`output_sha256`、`outputs[].path/sha256/records` 等）。
- SHA-256・件数の不一致は常に停止。エントリが見つからない場合は警告とし、`--strict` では停止する。

### 18.5 出力・レビュー

- 出力先は新規または空ディレクトリに限る。既存出力は上書きしない（`--force` は実装していない）。
- `identifier-review.csv` はWindowsのExcel向けにUTF-8（BOM付き）・CRLFで出力する。ハッシュは保存後のバイト列から計算する。
- `apply` は、機械生成列の改変、テンプレートにないreview_id、行の欠落・重複を拒否する。`confirm_same_work` には `evidence_url`（`http(s)://...` または台帳参照 `ledger:<evidence_id>`）が必要。
- レビュー結果は `identifier-review-decisions.jsonl` に別保存し、元ファイルは変更しない。

### 18.6 テスト

- `cd research` → `python -m pytest -q`
- 2026-12-04 実測：86 passed（Python 3.13 / Linux）。Windows実機では未実行。

# KANON research tools (KAS)

VoiceCraft Studio（リポジトリ直下）とは独立した、KANON Knowledge Acquisition System の研究用パッケージ。標準ライブラリのみで動作し、ネットワークにはアクセスしない。

## KAS-3.68 識別子照合・出典追跡・メタデータ補完

設計書：[docs/KAS-3.68_Identifier_Reconciliation_System_Design.md](docs/KAS-3.68_Identifier_Reconciliation_System_Design.md)（実装メモは18章）

### セットアップ（Windows CMD）

```bat
cd research
python -m pip install -e .[test]
```

### 監査・照合

```bat
python -m kanon.identifier_reconciliation ^
  --profile-report data\japanese-bibliographic-profile\bibliographic-profile-report.json ^
  --candidates data\fulltext-discovery\fulltext-candidates.jsonl ^
  --discovery-report data\fulltext-discovery\fulltext-discovery-report.json ^
  --out data\identifier-reconciliation
```

Provider原メタデータで識別子を補完する場合：

```bat
python -m kanon.identifier_reconciliation ^
  --profile-report data\japanese-bibliographic-profile\bibliographic-profile-report.json ^
  --candidates data\fulltext-discovery\fulltext-candidates.jsonl ^
  --discovery-report data\fulltext-discovery\fulltext-discovery-report.json ^
  --provider-metadata openalex=data\openalex-ja\openalex-works.jsonl ^
  --provider-metadata crossref=data\crossref-ja\crossref-works.jsonl ^
  --provider-report data\openalex-ja\openalex-discovery-report.json ^
  --provider-report data\crossref-ja\crossref-discovery-report.json ^
  --out data\identifier-reconciliation-2
```

主なオプション：

| オプション | 内容 |
|---|---|
| `--profiles` | プロフィールJSONLを明示（省略時はレポートから特定） |
| `--provider-metadata` | Provider原メタデータ。`<provider>=<path>` で指定、複数可 |
| `--provider-report` | Provider原ファイルのSHA-256を記録した実行レポート。複数可 |
| `--identifier-field` | 実データ固有の識別子フィールドを宣言：`doi=metadata.doi` |
| `--profile-id-field` / `--candidate-id-field` | レコードIDフィールドを明示 |
| `--strict` | 来歴未検証・不正行・ID欠落があれば終了コード2 |
| `--max-records` | 各ファイルの読込上限（検証用） |

出力先は新規または空のディレクトリのみ。既存の出力は上書きしない。

### レビュー適用

`identifier-review.csv` の `decision` / `reviewer` / `reviewed_on`（YYYY-MM-DD）/ `evidence_url` / `notes` だけを編集する。

```bat
python -m kanon.identifier_reconciliation apply ^
  --manifest data\identifier-reconciliation\identifier-reconciliation-manifest.json ^
  --reviews data\identifier-reconciliation\identifier-review.csv ^
  --out data\identifier-reconciliation-reviewed
```

決定値：`confirm_same_work`（`evidence_url` に `http(s)://...` または `ledger:<evidence_id>` が必須）、`reject_match`、`hold`、`request_more_evidence`。

### 照合ゼロ件の調べ方

`identifier-audit-report.json` の次の項目を確認する。

- `diagnosis.namespace_overlap`：DOI / OpenAlex / arXivごとの両側の異なり数と共通数
- `diagnosis.findings`：識別子の種類が一致しないプロフィール、実行IDの不一致など
- `field_inventory`：識別子の形をした値があるフィールドと、照合に使われているかどうか（`location_scanned_for_matching`）

照合に使われていないフィールドに当該レコード自身の識別子がある場合は、`--identifier-field` で宣言して再実行する。

### 安全上の約束

- タイトル・著者・年による照合はしない。完全一致でも自動確定はしない。
- 入力ファイルは変更しない（処理前後でハッシュを確認する）。
- Manifestには常に `network_accessed=false`、`fetch_authorized=false`、`training_eligible=false`、`fetch_authorized_count=0`、`training_eligible_count=0` を記録する。識別子が一致しても、本文の取得や学習の許可にはならない。

### テスト

```bat
cd research
python -m pytest -q
```

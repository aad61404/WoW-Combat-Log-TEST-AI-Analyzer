# 資料庫升級與 WCL 站點隔離

目前資料仍為 fixture，這個變更不代表已取得真實 WCL 資料。

## 為什麼要升級

以前只用 report code 當唯一識別，且未保存 `site`。現在以 `(site, code)` 唯一索引
隔離 `retail`、`classic`、`fresh`、`sod`、`vanilla`，更新一個站點不會覆寫其他站點。
`site` 指 WCL 的資料來源站點，不是角色伺服器或地區。

`0001_baseline` 固定舊版的四張表；`0002_report_site` 增加 site 並替換唯一索引。
API 啟動只檢查 Alembic 版本，不再自動建立或修改資料表。

## 開發環境操作

以下命令從專案根目錄執行，Windows Python 為 `.venv\Scripts\python.exe`，
macOS／Linux 改成 `.venv/bin/python`。先設定正確的 `DATABASE_URL`，請勿把真實憑證提交到 Git。

```powershell
.\.venv\Scripts\python.exe apps/api/migrate.py current
.\.venv\Scripts\python.exe apps/api/migrate.py upgrade
.\.venv\Scripts\python.exe apps/api/migrate.py check
```

- 全新空白 DB：`upgrade` 建立資料表與版本。
- 已有 Alembic 版本的 DB：`upgrade` 執行未完成的版本；重複執行不會重複匯入資料。
- 舊版 `create_all` 建立的 DB：預設拒絕接管，先停止寫入、備份並驗證還原，再明確執行：

```powershell
.\.venv\Scripts\python.exe apps/api/migrate.py upgrade --adopt-legacy
```

接管會檢查舊表的欄位、型別、主鍵、必要唯一索引與外鍵。缺表或不符合預期的結構會停止；
不要直接 stamp head 或刪表來繞過檢查。缺少後來才加入的 `demo_snapshots` 可以自動補建。

`make api` 與 Docker API 容器會先執行一般 `upgrade`；不會自動加上 `--adopt-legacy`。
Docker 的舊資料庫可先備份後執行 `docker compose run --rm --no-deps api python migrate.py upgrade --adopt-legacy`
（必須先建置新版 API image 並啟動 PostgreSQL），再啟動服務。

## 舊資料怎麼處理

未知站點的歷史戰報標為 `legacy`，仍保留在 DB，但正常 API 不會把它們當作 Retail 或其他站點的資料。
只有明確標記為 fixture／demo、report code 為 demo、site 為 retail 的既有快照，會將對應列標為 retail。

要重新取得某份歷史戰報，使用正確站點的 URL 匯入；新的已知站點列和 legacy 列會並存，
不會默默修改或刪除舊資料。上游仍需要合法 WCL 憑證。

```json
{"url":"AbCdEfGh12345678","site":"fresh"}
```

送到 `POST /api/reports/import`；再以 `GET /api/reports/AbCdEfGh12345678?site=fresh` 查詢。
若提供完整 URL，其網域優先於 JSON 的 site。省略 site 的純 code 仍預設 retail，
前端只貼純 code 目前也是 retail；其他站點請使用完整 URL。

## 備份與回復原則

升級前先停止應用程式寫入，PostgreSQL 使用 `pg_dump -Fc`，SQLite 在所有連線關閉後備份 DB 檔。
把備份放在不提交 Git 的位置，例如 `local-data/backups/`，並先還原至另一個測試 DB 驗證。

這兩個 migration 不提供 destructive downgrade：多站點可能有相同 code，不能安全地合併回舊唯一鍵。
需要回退時，先保存目前 DB，再將升級前備份還原到另一個資料庫，驗證後切換連線和相容舊版程式；
不要直接覆寫目前 DB。只有 `migrate.py current`／`check` 不執行 schema 變更。

2026-10-22 的本機備份位於 `local-data/backups/before-site-migration-20261022-a607f0a1/wow_analyzer.dump`，
已驗證可還原與升級；此檔不隨 Git 推送，其他電腦需自行備份。

## 測試

```powershell
.\.venv\Scripts\python.exe -m pytest apps/api/tests -q
```

預設使用隔離 SQLite。若要重跑 PostgreSQL 的 migration 測試，將 `TEST_POSTGRES_URL`
設為專用測試 DB 的 asyncpg URL，再執行 `tests/test_migrations.py`。
測試會建立隨機 `migration_test_*` schema，結束後僅清理自己建立的 schema；
帳號需要建 schema 的權限，不應使用正式環境連線。

測試涵蓋新建、接管舊 schema、反覆升級、錯誤拒絕與 transaction rollback、
保留子表和快照、ORM／migration 結構一致，以及不同站點的查詢／更新隔離。

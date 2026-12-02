AWFT 2026 自動更新

這份更新包適用於你目前已完成 2026 總覽匯入的本機平台。
它將「準備行情 → 模型逐日模擬 → 匯入 MySQL」整合成一個程序，
並在你執行設定後，透過 Windows 工作排程器自動執行。

若前一版出現 MySQL 1153
這個代碼表示資料封包超過 max_allowed_packet，與 MySQL 是否啟動是不同的問題。
前一版將整份 SQL 一次傳給資料庫；本版改為逐句傳送，提交前仍會核對所有結果。
1. 把本修正版的全部 10 個檔案複製到原本 awft_model_check 資料夾，同名檔案選擇取代。
2. 保持 XAMPP 的 MySQL 啟動。
3. 按兩下 RETRY_IMPORT_AND_SETUP.bat。
4. 工具會沿用最近一次 auto_update_runs 裡已完成的匯出結果，略過行情下載與模型重算。
5. 等待「自動更新成功」及「自動排程設定完成」，再開啟原本模型服務確認。
重試會另存備份，不會覆寫前一次的備份。
若先前匯出／行情檔已被移動、刪除或修改，工具會停止並提示改用正常設定工具重新更新。

第一次設定
1. 解壓縮，把裡面的 10 個檔案全部複製到桌面原本的 awft_model_check 資料夾。
   SETUP_AUTO_UPDATE.bat 要與原本 START_MODEL_SERVICE.bat、.venv、models、
   prepare_2026.py、account_simulator.py、export_overview_2026.py 放在同一層。
   這些檔案放在 awft_model_check，網站仍放在原本的 finance02。

2. 在 XAMPP 啟動 MySQL。要開網頁確認時，也啟動 Apache。
   如果原本的模型服務黑色視窗仍開著，先關閉那個「模型服務已啟動」視窗。

3. 按兩下 SETUP_AUTO_UPDATE.bat。
   工具會詢問網站資料夾，預設讀取原本串接紀錄；通常是：
   C:\xampp\htdocs\finance02
   路徑正確就直接按 Enter；其他路徑請輸入實際含有 portfolio_config.php 的網站資料夾。

4. 等待程式核對連線、下載完整已收盤行情、逐日模擬、備份並自動匯入資料庫。
   這次使用目前總覽批次的初始本金，沿用原本模型與買賣費用率。
   最後必須看到「自動排程設定完成」，才代表 Windows 排程已建立。
   「自動更新成功」表示本次資料已更新，還需要後面的排程建立也成功。
   這一步會直接匯入資料庫，不需要再到 phpMyAdmin 上傳 SQL。

5. 若要使用資金模擬，再按兩下原本 START_MODEL_SERVICE.bat。
   本工具已先備份並修改 model_web_service.py，使它能在完整行情更新後自動重新載入。
   這次重新開啟服務，是為了載入新程式；之後每日更新可自動讀取新的完成批次。

6. 開平台重新讀取，並執行 VIEW_AUTO_UPDATE_STATUS.bat，確認資料截止日、排程狀態與下次執行時間。

排程方式
- 預設每天早上 08:30，使用 Windows 的台北時區。
- 登入目前 Windows 帳戶後兩分鐘，另外補查一次。
- 電腦錯過原定執行時間時，Windows 也會依工作排程的補執行設定嘗試執行。
- 檢查的是美股日曆中已完成收盤、並超過行情發布緩衝時間的交易日。
- 沒有新交易日、且目前批次及程式版本完整一致，就略過下載、模擬與匯入。
- 有新資料時重新計算 2026 年初至最新完整交易日，包含中間漏掉的日期。
- 執行失敗時，排程每 15 分鐘再試，最多 4 次；失敗內容寫入本機記錄。
- 同一時間只允許一個自動更新程序執行。

執行條件
- 電腦需開機、喚醒、已登入設定排程的 Windows 帳戶，且可連上網路。
- XAMPP 的 MySQL 需啟動，才能備份、讀寫資料。
- 程式不會替你開機，也不會在關機期間更新。
- 這份排程使用目前帳戶，不需要把 Windows 登入密碼寫入檔案。
- 資料庫帳號密碼直接由網站原本的 portfolio_config.php 在本機讀取，不另存入更新設定。
- 請保留 awft_model_check 原本位置；移動資料夾後需重新執行設定，並移除舊位置的排程。

其他操作檔
RUN_UPDATE_NOW.bat：立即檢查並更新。沒有新交易日就略過。
VIEW_AUTO_UPDATE_STATUS.bat：查看資料截止日、最近記錄與 Windows 排程狀態。
REMOVE_AUTO_UPDATE.bat：移除這個資料夾的自動排程；已匯入的資料仍可正常查看。
RETRY_IMPORT_AND_SETUP.bat：沿用最近已完成的匯出結果重試匯入，再完成排程安裝。

若希望每天其他時間更新，可從此資料夾的命令提示字元執行：
SETUP_AUTO_UPDATE.bat --time 09:00
要強制在同一交易日重新下載及計算，可執行：
RUN_UPDATE_NOW.bat --force

更新流程與資料保護
- 新行情先寫到本次暫存資料夾，驗證完成後才切換到模型使用的 data_2026。
- 模型權重沿用原有檔案，不會在每天更新時重新訓練。
- 寫入前保存本機 2026 年資料庫備份，並保存原本模型行情檔。
- 匯入時檢查 SQL 檔案雜湊、日期、筆數、批次與期末帳戶金額。
- 依本工具的十六進位字串 SQL 格式，逐句傳送並預先檢查單句大小，避免整份檔案觸發封包上限。
- SQL 的 COMMIT 會留到檢查通過後才執行；匯入或核對失敗則回復本次資料庫交易。
- 匯入失敗時，同步還原原本 data_2026 的模型行情檔。
- 本工具要求原有 3 張資料表使用 InnoDB，以便上述交易回復生效。
- 2021～2025 的資料沿用原紀錄；自動更新僅寫入 2026 股票日期及總覽批次。
- 每次重新下載會使用當時資料來源的還原價格，資料來源修訂時，歷史模擬數值也可能變動。
- 這份更新包的年度固定為 2026；跨到新年度時，需要另外準備該年度的匯出及總覽設定。

記錄與備份位置
auto_update_logs/latest.log：最近一次執行記錄。
awft_auto_update_status.json：最近檢查時間、截止日與成功／失敗狀態。
auto_update_runs/run_日期時間/overview_export：本次 SQL、快照與匯出完成報告。
auto_update_runs/run_日期時間/database_before_2026.json：寫入前的 2026 資料庫備份。
auto_update_runs/run_日期時間/previous_data_2026：切換前的模型行情。
website_backups/before_auto_update_日期時間/model_web_service.py：修改前的模型服務。
記錄與備份會保留在你的電腦，方便核對；長期使用會累積檔案。

如果失敗
先看錯誤視窗，或開 auto_update_logs/latest.log。
若顯示連不到 MySQL，先確認 XAMPP 的 MySQL 已啟動。
其他資料庫錯誤會依代碼提供不同提示；1153 對應封包限制，不表示資料庫未啟動。
若顯示 Windows 排程建立失敗，這次尚未完成自動排程；仍可用 RUN_UPDATE_NOW.bat 手動一鍵更新。
請回傳錯誤畫面或 latest.log，以便核對實際環境。

驗證範圍
已用原有模擬器的合成行情結果測試：完整更新、無新交易日略過、程式改版後重算、
下載或匯出失敗時停止、匯入失敗還原行情、重複執行鎖，以及模型服務自動重載與驗證失敗保留原批次。
PHP 匯入控制已在 PHP 8.5 執行測試，使用資料庫測試替身確認成功才提交、
SQL 錯誤／筆數錯誤／舊年度異動／帳戶金額錯誤均回復交易。
另以 223 天、6,690 筆、約 4.8 MB 的測試 SQL 重現舊版在 1 MiB 封包限制下的 1153；
修正版逐句匯入通過，該測試最大單次 SQL 為 21,389 位元組。
也已測試沿用前版失敗記錄重試、重試成功後重複執行，以及模型變更時拒絕沿用舊結果。
PHP 語法及 PowerShell 腳本語法已檢查。
實際 Windows 工作排程、XAMPP MySQL 與真實行情連線，需要依上述步驟在你的電腦完成驗證。

參考文件
https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasktrigger
https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset
https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtaskprincipal

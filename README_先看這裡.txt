2026 AWFT 總覽更新包

用途
讓「行情與資產總覽」的 2026 年日期能顯示圓環圖、橫條圖、剩餘現金與持股明細。
沿用 awft_model_check 裡已完成串接的模型與逐日模擬引擎。

操作步驟
1. 將這個壓縮檔解壓縮，把裡面的 6 個檔案全部複製到原本的 awft_model_check 資料夾。
   RUN_EXPORT_2026.bat 要與原本 START_MODEL_SERVICE.bat、account_simulator.py、
   manifest.json、.venv、models 和 data_2026 放在同一層。

2. 如果想更新到最近的已完成行情，先執行原本的 RUN_PREPARE_2026.bat，等候成功。
   如果沿用目前已準備的行情，可直接進行下一步。

3. 按兩下 RUN_EXPORT_2026.bat。
   工具會使用原實驗本金 1,000,000 美元、零持股，從 2026 年第一個交易日開始模擬。
   沿用收盤決策、下一交易日還原開盤價成交、買賣各 0.10% 費用的規則。
   日期上限為 data_2026/data_ready.json 記載的已準備資料截止日。
   出現「2026 總覽匯出成功」後，記下畫面列出的 SQL 檔案路徑。
   它位於 overview_2026_output/run_日期時間/01_import_2026.sql。

4. 按兩下 INSTALL_OVERVIEW_2026.bat。
   輸入現在使用的平台資料夾，例如 C:\xampp\htdocs\finance02。
   如果預設路徑正確，直接按 Enter。
   工具會先核對檔案格式，再備份、修改 get_portfolio.php 與 portfolio.js，
   並加入 portfolio_2026.php。資料庫帳號與 portfolio_config.php 保持原設定。
   目前支援原投資組合視窗、買入前三名、以及最新橫條圖版本。
   若遇到其他版本，工具會顯示需核對的檔案，請回傳該檔案或錯誤畫面。

5. 在 XAMPP 啟動 Apache 與 MySQL。
   打開 http://localhost/phpmyadmin/ → 選擇 us → 上方「匯入」。
   選擇本次輸出的 01_import_2026.sql，格式選 SQL，按下方「執行／匯入」。
   這裡要匯入 SQL；reinforce_2026.csv 是供檢查的副本，不需另外匯入。

6. 匯入成功後，回到 http://localhost/finance02/k.html，按 Ctrl+F5。
   選擇已匯入範圍內的 2026 年交易日，查看當日投資組合。
   第一天為全現金，第一批決策到第二個交易日才成交；可先選後面的日期確認。
   實際日期範圍會顯示在匯出成功訊息與 export_complete.json。
   讀取已匯入的總覽只需要 Apache/MySQL；資金模擬功能仍依原方式啟動模型服務。

這次寫入的資料
- us.reinforce：新增或更新 2026 年的 8 個原有欄位，每個交易日固定 30 筆。
- us.awft_overview_snapshots：保存 2026 每日實際模擬現金、持股、收盤估值與權重。
- us.awft_overview_batches：記錄目前總覽採用的資料批次、期間與模型檢查碼。
- 2021～2025 紀錄沿用原有資料；SQL 不包含刪除指令。
- 同一日期重新匯入會更新該日結果。建議每次都匯出並匯入完整的年初至資料截止日。
- 若改用較短期間重新匯入，總覽依本次批次顯示；reinforce 可能仍保留較晚的舊紀錄。

欄位口徑
- executed_shares：當日實際成交的模擬股數；買入為正、賣出為負，無成交為 0。
- signal：依實際成交標示 Buy/Sell/Hold；不是最後一天尚未成交的模型要求。
- trade_price：有成交時為實際模擬成交價；Hold 時保存當日收盤價。
- prev_total_asset：前一交易日收盤總資產；年度第一天為初始本金。
- cash_flow_ratio：沿用你原本定義，按昨日收盤價估算的交易現金流 ÷ 昨日總資產。
  買入為負、賣出為正，不含費用；資料存小數比例，例如 0.05 顯示為 5%。
- portfolio_weight：當日收盤持股市值 ÷ 當日收盤總資產，同樣存小數比例。
- 2026 總覽直接讀取帳戶快照，現金依實際開盤成交價及費用計算。
- 若頁面有買入前三名，金額使用實際模擬成交價，其投入比例也使用實際成交額。
- 模型維持原有還原價格與模擬股數口徑，且 2026 年內不重新訓練模型。

匯出完成的檔案
01_import_2026.sql：唯一需要匯入 phpMyAdmin 的檔案。
reinforce_2026.csv：原有 8 欄的 CSV 副本。
daily_portfolio_2026.json：逐日帳戶快照。
export_complete.json：資料期間、模型來源、筆數、期末摘要與檔案檢查碼。

匯入後查詢
在 phpMyAdmin 的 SQL 分頁貼上：

SELECT COUNT(*) AS records_2026, MIN(`date`) AS first_date, MAX(`date`) AS last_date
FROM `us`.`reinforce`
WHERE `date` >= '2026-01-01' AND `date` < '2027-01-01';

SELECT `year`, `first_date`, `last_date`, `initial_cash`
FROM `us`.`awft_overview_batches` WHERE `year` = 2026;

需要還原網站時
工具會顯示 website_backups/before_overview2026_日期時間 的原檔備份位置。
把該備份中的 get_portfolio.php 和 portfolio.js 複製回原平台資料夾，即可恢復原總覽讀取方式。

驗證範圍
已用原逐日模擬器配合合成行情檢查：不同開盤／收盤價格、買入、賣出、
Hold 有持股、現金不足部分成交、零成交、現金與總資產、權重合計、無效結果拒絕、
SQL 範圍與快照內容、安裝備份與重複執行，以及兩種前端版本。
實際 2026 行情及你電腦上的 PHP/MySQL 串接，需依上述步驟在你的電腦執行確認。

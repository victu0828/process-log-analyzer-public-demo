# 更新紀錄

格式參考 [Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)，版本號採用 [語意化版本](https://semver.org/lang/zh-TW/)。

## [0.3.0]

### 新增
- 多份 log 趨勢：命令列 `trend` 與 GUI「多份趨勢」分頁。依 log 開始時間排列，標出 Die 週期和其他份差很多的 log 與差最多的步驟，5 份以上時檢查是否持續變慢。可以直接讀以前輸出的 `report_summary.json`。
- 自訂規則檔：`--rules` 與 GUI「自訂規則檔」欄位，用 JSON 補充時間組成分類、警示、正常的 FAILED 與門檻。範例見 `examples/rules_example.json`。
- 晶圓座標圖與 Excel `Die座標週期` 工作表：每個 XY 位置的 Die 週期。
- JSON 摘要新增 `die_steps`（每顆 die 的步驟平均秒數）與 `options.rules`。
- 測試從 19 個增加到 34 個。

### 變更
- 時間組成圖的每個類別固定用同一個顏色，不同報告可以對著看，配色也改成色盲較容易分辨的組合。佔比不到 0.5% 的類別在圖上併入「其他」，表格不變。
- 異常慢步驟的計算加快。同一步驟有幾千筆超過 10 秒時，從數秒降到不到 0.1 秒，結果相同。

### 修正
- 機台中斷前後剛好是同一個輪詢步驟時，中斷時間不再被算成等待時間，session 也會正確切開。
- 舊報告正被其他程式開著（例如 Windows 上的 Excel）時，改存成新檔名，不再讓整次分析失敗。
- log 訊息含控制字元時，Excel 不再寫入失敗。
- 有裝 `psutil` 時，小於 10 萬的 `--max-events` 不再被自動調高。
- 帶 BOM 的 UTF-8 檔案，第一行不再被當成格式不符。
- 沒有寫入權限等檔案錯誤，命令列改顯示簡短訊息，不再印出整段追蹤紀錄。
- GUI 視窗縮窄時，提示文字會跟著換行。
- 比對摘要提到的欄位名稱改成實際的 `status`。

## [0.2.4]

第一個公開版本。

### 變更
- 時間組成的「軸移動」分類只用通用規則判斷（步驟名含 `Move`、以 `[` 開頭的軸名，或訊息含 `move`），不再列出特定 recipe 的步驟名稱。用範例 log 與測試確認分析結果不變。

## [0.2.3]

### 新增
- Die 流程自動偵測：`--die-process` 預設改為 `auto`，選送出 `BIN` 回覆最多的流程。
- 握手 listener 自動偵測：新增 `--listener`（GUI 也有對應欄位），預設 `auto`，選最常緊接在 Send Answer 之後啟動的 subprocess（至少 3 次）。
- 摘要第一段寫出實際使用的 Die 流程與握手 listener；Excel「說明」工作表與 JSON 的 `resolved` 欄位也會記錄。
- `examples/make_sample_log.py` 與 `examples/sample_process.log`：完全虛構的範例 log（編造的 recipe、40 顆 die），涵蓋輪詢、subprocess、清針、異常慢步驟、訊息視窗、外部程式失敗等情境。
- `tests/test_analyzer.py`：19 個 unittest，只用虛構資料，涵蓋耗時算法、輪詢壓縮、自動偵測、Die 週期、握手歸屬、異常判斷、警示、日/月/年日期、`.gz`、session 切段、比對、所有輸出格式與命令列。
- 命令列每個選項都有說明文字；`-h` 說明 `gui` / `--gui` 與舊寫法；`--formats` 說明可用別名。
- 採用 MIT 授權（`LICENSE`），README 與程式檔頭加註由 AI 輔助完成。

### 變更
- 比對輸出的欄位名稱統一為英文，方便程式讀取：
  - 步驟比對：`狀態`、`類型`、`基準`、`Δ_s`、`Δ_median_s`、`median_比值` 改為 `status`、`type`、`basis`、`delta_s`、`delta_median_s`、`median_ratio`。
  - 指標比對：`指標`、`B-A`、`變化%` 改為 `metric`、`diff`、`change_pct`。
  - Die 組成比對：`類別`、`A_中位_s`、`B_中位_s`、`B-A_s` 改為 `category`、`A_median_s`、`B_median_s`、`diff_s`。
  - 其他：`Δmean_run_s`、`Δmedian_s` 改為 `delta_mean_run_s`、`delta_median_s`；`來源` 改為 `source`；Excel「說明」工作表欄位改為 `item`、`value`。
- 內建說明與 README 的範例改用虛構的範例 log（`examples/sample_process.log`）。
- 說明中的路徑與換行範例改為各作業系統通用的寫法。
- README 截圖改用虛構範例 log 產生。
- `.gitignore` 排除所有 log，但保留 `examples/sample_process.log`。

### 修正
- `compare` 不再接受沒有作用的 `--no-events-csv`（比對本來就不輸出 events.csv）。
- 舊寫法打錯檔名時，直接提示找不到檔案，而不是顯示看不懂的參數錯誤。
- 說明頁「開啟報告」的描述與實際行為一致（依序開 HTML、PDF、Markdown、Excel、JSON 中第一個有產生的）。
- 內建說明的效能數字與 README 一致。

### 注意
- 讀取比對 Excel 或 JSON 的外部腳本，需要改用新的英文欄位名稱。

## [0.2.2]

### 變更
- 用語統一：父流程 / 子流程改為 **mainprocess** / **subprocess**，報告、Excel 工作表與欄位、圖表標題、GUI 訊息、說明頁都一起更新。
  - Excel 工作表：`子流程等待`、`子流程明細`、`子流程比對` 改名為 `subprocess等待`、`subprocess明細`、`subprocess比對`。
  - 欄位：`parent`、`child` 改名為 `mainprocess`、`subprocess`。
  - JSON：`child_waits` 改名為 `subprocess_waits`。
  - 時間組成類別「等待子流程」改為「等待 subprocess」。
- 說明文件改為通用描述，並提醒「請確認輸入是正確格式的 process log」。檔頭說明補上 log 格式範例與用語定義。

### 新增
- 摘要加入「等待最久的 subprocess」前三名（mainprocess → subprocess、總分鐘數、次數）。
- 說明頁 4.4 加入 mainprocess / subprocess 的定義與例子。
- `CHANGELOG.md`。

## [0.2.1]

### 新增
- 輸出格式可勾選：HTML、PDF、Excel、Markdown、JSON、PNG（命令列 `--formats`，可用 `all`）。
- PDF 報告：只靠 matplotlib 產生，含摘要、每張圖一頁、重點表格。
- JSON 指標摘要，方便長期追蹤每片 wafer。
- HTML 報告：目錄、深淺色自動切換與手動切換按鈕、列印排版與「列印 / 存 PDF」按鈕。
- GUI「說明」分頁：完整使用說明與分析依據，左側目錄可跳轉。
- GUI 外觀：跟隨系統 / 淺色 / 深色；偵測 Windows、macOS、Linux 的深淺色設定並自動切換；Windows 深色標題列。
- GUI 縮放：高 DPI 支援、Ctrl + 加號 / 減號 / 滾輪縮放字體、Ctrl+0 還原。
- GUI 版面：視窗變窄時勾選框與按鈕自動換行；執行列固定在下方；上半部空間不足時出現捲軸；上下區塊可拖動。
- GUI 記住主題、字體大小、輸出資料夾、輸出格式、視窗大小（使用者資料夾的 `.process_log_analyzer.json`）。
- 支援 日/月/年 時間戳（自動判斷）與只寫日期的時間範圍。

### 修正
- session 切段改用篩選前的全機台紀錄判斷，只看部分流程時不會誤切。
- 比對時「每小時」基準改用有效時間（扣掉機台中斷）；「每顆die」與「每小時」分開排序，圖只畫同一種基準。
- Die 週期改從上一顆 BIN 起算，類別秒數加總等於週期。
- 「全域空檔」不再把輪詢中的時間誤報為空檔。
- 超過時間範圍結束時間後提早停止讀檔。
- 依可用記憶體下修事件上限時，不再改動使用者傳入的設定。
- 沒裝 openpyxl 時回傳實際寫出的 CSV 位置。
- 警示次數改以原始行數計算，與 FAILED 口徑一致。
- 中文說明與執行紀錄改為逐字換行，不再在奇怪的位置斷行。

## [0.2.0]

### 新增
- tkinter GUI：單一分析、比對兩份 Log、進度條、取消、開啟報告與資料夾。
- 比對兩份 log（或同一份 log 的兩個時間段）：指標比對、步驟比對、Die 時間組成、subprocess 等待、Prober 握手、警示與異常比對，附比對圖表。
- 命令列子命令 `analyze`、`compare`，保留舊寫法。
- 大檔保護：串流讀取、支援 `.gz`、連續重複輪詢在讀取時壓縮、時間 / 流程 / 行數篩選、事件數上限（可依 psutil 自動下修）、單行長度上限、Excel 每表列數上限、大檔自動略過 events.csv、記憶體不足時給建議。
- session 切段：整台機台長時間無紀錄時分段計算，Die 週期依每段 die 流程重新起算。

### 修正
- 一份 log 含多片 wafer 或軟體重開時，Die 週期不再跨越兩片之間的空檔。
- 比對時間段被切到半顆 die 時，每顆 die 的步驟貢獻只用完整、穩定狀態的 die 計算。

## [0.1.0]

### 新增
- 單一 process log 分析：步驟耗時（同流程相鄰兩行相減）、輪詢等待區塊、subprocess 等待、Prober/Tester 握手等待、每顆 Die 週期與時間組成、異常慢步驟（leave-one-out 中位數）、警示規則、FAILED 分類。
- 輸出 HTML 報告、Excel 明細、events.csv。

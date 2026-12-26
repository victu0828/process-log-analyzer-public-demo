[English](README.md) | 繁體中文

# Process Log Analyzer

![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

版本 0.3.0。單一檔案的 Python 工具，有 GUI 也有命令列。

自動化測試 / 探針機台的 process log 很難直接讀：好幾個背景流程同時執行、交錯寫入，其中一大半是每幾毫秒一行的輪詢紀錄，還有成千上萬行其實不是錯誤的 `FAILED`。這支工具把這種 log 整理成四樣東西：每顆 die 的週期時間拆解、等待分析（等 subprocess、等 Prober/Tester）、異常偵測（特別慢的步驟、警示、需要檢查的 FAILED），以及兩份 log 或同一份 log 兩個時間段的 A/B 比對。累積了很多份 log 時，可以排成趨勢，找出哪一份變慢。

它只讀 log，不連機台，也不會改動原始檔。

## 快速試用

```
pip install -r requirements.txt
python process_log_analyzer.py analyze examples/sample_process.log -o out --formats html,pdf,xlsx
```

`examples/sample_process.log` 是 repo 附的虛構範例 log（編造的 recipe、40 顆 die），不需要真實資料就能試遍所有功能。不帶參數執行就會開 GUI。

## 目錄

- [快速試用](#快速試用)
- [截圖](#截圖)
- [主要功能](#主要功能)
- [輸入格式](#輸入格式)
- [安裝與執行](#安裝與執行)
- [命令列用法](#命令列用法)
- [自訂規則檔](#自訂規則檔)
- [分析原理](#分析原理)
- [輸出](#輸出)
- [效能與大檔](#效能與大檔)
- [限制](#限制)
- [專案結構](#專案結構)
- [隱私](#隱私)
- [版本紀錄](#版本紀錄)
- [授權](#授權)
- [AI 輔助開發](#ai-輔助開發)

## 截圖

以下截圖都是用虛構的範例 log 產生的。

主畫面（淺色主題）：

![GUI 主畫面，淺色主題](docs/screenshots/gui_light.png)

內建說明頁（深色主題）：

![GUI 內建說明頁，深色主題](docs/screenshots/gui_dark_help.png)

每顆 die 的週期分解圖：

![每顆 die 的週期分解圖](docs/screenshots/report_die_breakdown.png)

A vs B 步驟比對圖：

![A vs B 步驟比對圖](docs/screenshots/compare_steps.png)

多份 log 的 Die 週期趨勢：

![多份 log 的 Die 週期趨勢](docs/screenshots/trend_cycle.png)

晶圓座標圖：

![晶圓座標圖](docs/screenshots/report_die_map.png)

## 主要功能

**兩種操作方式**

- GUI（tkinter）：單一分析、比對兩份 Log、多份趨勢、說明四個分頁，有進度列與取消鈕，完成後可直接開啟報告或輸出資料夾。
- 命令列：`analyze`、`compare`、`trend` 三個子命令，適合批次處理或排程。

**三種分析**

- 單一分析：步驟耗時統計、輪詢等待區塊、subprocess 等待、Prober/Tester 握手等待、每顆 die 的週期與時間組成、異常慢的步驟、警示事件、FAILED 分類。
- 不用設定：Die 流程與握手 listener 會從 log 自動偵測，也可以手動指定。
- 比對：指標、步驟、流程、subprocess 等待、握手等待、die 時間組成、警示都並排比較。A、B 可以是兩個檔，也可以是同一個檔的兩個時間段（例如改參數前後）。
- 趨勢：很多份 log 依時間排列，標出 Die 週期和其他份差很多的那幾份與主要原因，也會提醒每份只慢一點但持續變慢的情況。可以直接讀以前輸出的 `report_summary.json`。
- 晶圓座標圖：每個 XY 位置的 Die 週期，看慢的 die 是否集中在某一區。
- 自訂規則檔：recipe 命名不同時，用 JSON 補充分類、警示與門檻，不用改程式。

**輸出格式**

- 六種可複選：`html`、`pdf`、`xlsx`、`md`、`json`、`png`，預設是 `html` 加 `xlsx`。
- HTML 報告是單一檔案，有目錄、深淺色切換與列印用排版。

**GUI 細節**

- 主題可選跟隨系統、淺色、深色。跟隨系統時會偵測 Windows、macOS、Linux 的設定並自動切換。
- 字體縮放：`Ctrl` 加 `+` / `-` / 滾輪，`Ctrl+0` 還原，支援高 DPI。
- 自適應版面：視窗變窄時勾選框與按鈕自動換行，上下區塊的分隔線可拖動。
- 主題、字體大小、輸出資料夾、輸出格式、視窗大小會記在使用者資料夾的 `.process_log_analyzer.json`。

**大檔保護**

- 串流讀取、直接讀 `.gz`、讀取時就壓縮輪詢行、事件數上限、時間與流程篩選。細節見[效能與大檔](#效能與大檔)。

## 輸入格式

每行一筆紀錄，用 Tab 分隔：

```
時間戳<TAB>Background(流程)<TAB>步驟編號<TAB>"步驟名":<TAB>訊息[<TAB>額外欄位]
```

一行虛構的範例（`<TAB>` 代表實際的 Tab 字元）：

```
3/14/2031 09:15:02.417<TAB>Background(Main)<TAB>120<TAB>"Adv Delay: 1000ms":<TAB>Advanced Delay successfull. Wait for 1000 ms
```

- 時間戳是 `月/日/年 時:分:秒.毫秒` 或 `日/月/年 時:分:秒.毫秒`（24 小時制）。程式會自動判斷是哪一種：先看前 5000 行有沒有大於 12 的日期欄位，分不出來時再看跨日時是哪一段在變。整份 log 只有一天又無法分辨時，以月/日/年解讀，並在摘要註明。
- 編碼先試 UTF-8，不是的話當成 cp1252。
- 欄位不足 5 個或日期不合理的行會被略過並計數，摘要會寫出略過幾行。

**使用前請確認輸入是正確格式的 process log。** 這支工具不會嘗試猜測其他格式；格式不對的檔案只會得到「沒有解析到任何資料」。

## 安裝與執行

需求：

- Python 3.8 以上
- `pandas`、`matplotlib`、`openpyxl`
- GUI 需要 `tkinter`（Windows 與 macOS 的官方 Python 安裝檔內建；多數 Linux 發行版要另外裝系統套件，例如 `python3-tk`）
- `psutil` 可選，有裝的話會依可用記憶體自動調低事件數上限

```
pip install -r requirements.txt
pip install psutil    # 可選
```

工具本身是單一檔案，不需要安裝，下載 `process_log_analyzer.py` 就能執行。

不帶參數就開 GUI：

```
python process_log_analyzer.py
```

GUI 的基本流程是選 log 檔、視需要填時間範圍、勾選輸出格式、按「開始分析」。完整的操作說明、每個設定欄位的意義與常見問題都在 GUI 的「說明」分頁裡。

## 命令列用法

```
python process_log_analyzer.py                              # 開 GUI
python process_log_analyzer.py gui                          # 同上
python process_log_analyzer.py analyze LOG [選項]            # 單一分析
python process_log_analyzer.py compare LOG_A LOG_B [選項]    # 比對
python process_log_analyzer.py trend LOG... [選項]           # 多份 log 的趨勢
python process_log_analyzer.py analyze -h                   # 看全部選項
python process_log_analyzer.py --version
```

### 範例

以下檔名都是虛構的。

```
# 單一分析，輸出到 out 資料夾
python process_log_analyzer.py analyze sample.log -o out

# 只看某段時間，並輸出四種格式
python process_log_analyzer.py analyze sample.log -o out --since 09:00 --until 11:30 --formats html,pdf,xlsx,json

# 排除吵雜的流程，指定 Die 流程名稱
python process_log_analyzer.py analyze sample.log.gz -o out --exclude monitor,heartbeat --die-process Die_Test

# 比對兩份 log
python process_log_analyzer.py compare before.log after.log -o cmp --label-a 調整前 --label-b 調整後

# 同一份 log 比對兩個時間段
python process_log_analyzer.py compare sample.log sample.log -o cmp --since-a 09:00 --until-a 10:00 --label-a 前段 --since-b 10:30 --until-b 11:30 --label-b 後段

# 資料夾裡所有 log 的趨勢，差 5% 以上就標記
python process_log_analyzer.py trend logs/ -o trend --threshold 5

# 用以前輸出的 JSON 摘要做趨勢，不用重讀原始 log
python process_log_analyzer.py trend history/*/report_summary.json -o trend

# 套用自訂規則
python process_log_analyzer.py analyze sample.log -o out --rules my_rules.json
```

### 選項

| 選項 | 說明 | 預設 |
| --- | --- | --- |
| `-o`, `--out` | 輸出資料夾 | `log_analysis` |
| `--formats` | 輸出格式，逗號分隔：`html,pdf,xlsx,md,json,png`，或 `all` | `html,xlsx` |
| `--since`, `--until` | 時間範圍（`analyze` 用） | 整份 |
| `--since-a`, `--until-a`, `--since-b`, `--until-b` | A、B 各自的時間範圍（`compare` 用） | 整份 |
| `--label-a`, `--label-b` | 報告裡 A、B 的顯示名稱（`compare` 用） | 空白 |
| `--include` | 只看這些流程，逗號分隔。名稱包含即符合，不分大小寫 | 全部 |
| `--exclude` | 排除這些流程，規則同上。先套 `--include` 再扣掉 `--exclude` | 無 |
| `--die-process` | Die 流程名稱。`auto` 會自動選送出 `BIN` 回覆最多的流程；手動指定時要填完整名稱，大小寫要一致 | `auto` |
| `--listener` | 握手用的 listener subprocess。`auto` 會自動選最常緊接在 Send Answer 之後啟動的 subprocess（至少 3 次） | `auto` |
| `--rules` | 自訂規則檔 (JSON)，見[自訂規則檔](#自訂規則檔) | 無 |
| `--threshold` | Die 週期中位數和其他份差幾 % 以上要標記（`trend` 用） | `10` |
| `--max-lines` | 最多讀幾行原始 log，從檔案第一行算起。0 為不限 | `0` |
| `--max-events` | 壓縮後的事件數上限，用來保護記憶體 | `2000000` |
| `--no-collapse` | 不壓縮連續重複的輪詢行 | 壓縮 |
| `--no-events-csv` | 不輸出逐筆事件的 `events.csv`（只有 `analyze` 有） | 輸出 |
| `--no-charts` | 不畫圖 | 畫圖 |
| `--top` | 「耗時最多的步驟」列幾筆 | `30` |

時間範圍可以寫成：

- `09:00` 或 `09:00:15`：只寫時刻，日期用 log 第一行的那一天。兩端都只寫時刻且結束比開始早時，結束算成隔天。
- `2031-03-14 09:00` 或 `3/14/2031 09:00`：完整日期時間。跨日的 log 請用這種寫法。
- `2031-03-14`：只寫日期。當開始時間是當天 00:00，當結束時間是當天 23:59:59.999。

比對時，流程篩選、Die 流程名稱與各種上限是 A、B 共用的，只有時間範圍可以分開設。

### 舊寫法

第一個參數如果是一個存在的檔案，就當成 `analyze`：

```
python process_log_analyzer.py sample.log
```

檔名打錯時會直接提示找不到檔案。`--formats` 也接受別名 `excel`、`markdown`、`htm`、`images`；`gui` 或 `--gui` 等同不帶參數。

## 自訂規則檔

內建的分類與警示靠英文關鍵字判斷，recipe 命名不同時可能不準。用 `--rules`（GUI 是「自訂規則檔」欄位）給一個 JSON 檔補充，四個部分都可以省略：

```json
{
  "categories": [
    {"name": "接觸 (Z 軸)", "step": "^\\(Z_TABLE"}
  ],
  "alerts": [
    {"name": "清針", "pattern": "Starting Process: Clean Needles"}
  ],
  "normal_failed": ["Message Open Time"],
  "thresholds": {"slow_die_ratio": 1.2, "outlier_factor": 5, "outlier_min_s": 10}
}
```

| 欄位 | 作用 |
| --- | --- |
| `categories` | die 時間組成的分類。`step` 比對步驟名、`msg` 比對訊息，都寫就要同時符合。在內建規則之前判斷 |
| `alerts` | 額外的警示，`pattern` 比對訊息 |
| `normal_failed` | 步驟名或訊息含這些字的 FAILED 視為正常，不列入「需檢查」 |
| `thresholds` | 慢的 die 倍數（預設 1.3）、異常慢步驟的倍數（預設 5）與最少秒數（預設 10） |

`step`、`msg`、`pattern` 是不分大小寫的正規表示式。`_` 開頭的欄位當成註解。內容有錯時會停下來並指出是哪一條。可以從 [`examples/rules_example.json`](examples/rules_example.json) 改起。

## 分析原理

### 步驟耗時

log 的每一行是在步驟**完成時**寫入的，所以：

> 步驟耗時 = 同一個流程這一行的時間，減掉同一個流程上一行的時間

這個假設可以用長度已知的延遲步驟驗證。名為 `Adv Delay: 1000ms` 的步驟，用這個算法應該得到大約 1.00 秒；如果把時間戳誤當成步驟開始時間，數字就對不上。

多個流程同時執行，行與行交錯，所以耗時一定要**按流程分開算**。拿相鄰兩行直接相減，得到的常常是兩個不相干流程之間的時間差。另外，`Start` 行與每個流程每一段的第一行沒有耗時。

### 輪詢行壓縮

機台在等待時會反覆執行同一個步驟，每次都寫一行，這類紀錄可以佔掉 log 的一大半。讀取時的壓縮規則：

- 同一個流程裡，下一行和上一筆事件的步驟編號、步驟名、結果分類（OK / FAILED 等）都相同，就併進上一筆。
- `Start` 和 `End` 永遠不併。別的流程插進來的行不影響。
- 併起來的事件記錄重複次數、首尾時間與最後一次的訊息。它的耗時是整段等待的長度。

所以統計表裡有兩個容易混淆的欄位：

- `count`：事件筆數。一整段輪詢算 1 筆。
- `executions`：原始行數。一整段輪詢重複幾次就算幾次。

`count` 遠小於 `executions` 的步驟就是輪詢步驟，它的 `median_s` 代表「每次等待多久」，不是「每次輪詢多久」。總耗時 `total_s` 不論開關壓縮都幾乎一樣。

### Session 切段

整台機台（所有流程）超過 30 分鐘沒有寫任何一行，就視為軟體重開或 log 中斷，前後切成不同 session，耗時不跨 session 計算。這個判斷用的是**篩選前**的全部紀錄，所以即使用 `--include` 只看一個流程，也只有整台機台真的停下來時才會切段。

### mainprocess 與 subprocess

- **mainprocess**：用 `Run X` 啟動另一個流程，再用 `Check Process State: X` 等它結束的流程。
- **subprocess**：被啟動的那個流程 X。

這是相對關係，同一個流程可以是某個流程的 subprocess，同時又是另一個流程的 mainprocess。

等待時間 = mainprocess 的 `Run X` 那一行，到同一個 mainprocess 第一次出現成功的 `Check Process State: X` 那一行。

**重複計算的提醒**：mainprocess 等待 subprocess 的時間已經包含 subprocess 自己執行的時間。步驟耗時統計是每個流程各自的帳，跨流程加總之前要先扣掉 `Check Process State` 類的步驟，否則同一段時間會被算兩次。這也是各流程的 `total_s` 加起來會比 log 的時間長度還長的原因之一。

### Prober/Tester 握手等待

流程送出回覆（`Ethernet Server Send Answer`）之後，會啟動一個 listener subprocess 等對方的下一個指令。listener 預設自動偵測：選最常緊接在回覆之後被啟動的 subprocess（至少 3 次），也可以用 `--listener` 指定。程式把每一次 listener 等待，記在**同一個 mainprocess 在它之前最近一次送出的回覆**名下。意思是「我們送出這個回覆之後，對方過了多久才送下一個指令」。分組時只留指令關鍵字（最多前兩個字，數字拿掉）。

這樣可以分清楚時間是花在機台自己的動作上，還是花在等外部設備。

### Die 週期

- **切法**：Die 流程預設自動偵測，選送出 `BIN` 回覆最多的流程，也可以用 `--die-process` 指定。在 Die 流程裡，送出以 `BIN` 開頭的回覆視為一顆 die 結束。一顆 die 的週期是兩次 BIN 之間的時間。還沒送出 BIN 的半顆 die 不列入。
- **穩定狀態**：每一段的第一顆是從流程 `Start` 算到第一個 BIN，包含初始化與第一次對位，通常長很多。算中位數、平均與時間組成時會排除每段的第一顆。排除後剩不到 2 顆時就不排除。
- **時間組成**：die 裡的每個步驟依步驟名的關鍵字規則歸類，依序判斷，先符合的先算。類別包括 Prober/Tester 回覆等待、等待 subprocess、光學對位掃描（例如 `Profile Scan`）、固定延遲、軸移動、DAQ/光功率讀值、資料存檔、SECS/GEM、Vision，都不符合的歸到「其他」。各類別秒數加總等於週期。
- **每顆 die 的步驟貢獻**：某個步驟在一顆 die 裡平均總共佔幾秒。只用**完整而且是穩定狀態**的 die 計算，所以數字不受時間窗長短與 die 數多寡影響，兩份 log 可以直接相減。
- **慢的 die**：週期超過穩定狀態中位數 1.3 倍的 die，摘要會列出最慢的 5 顆，並附上該顆裡超過 60 秒的步驟。

- **晶圓座標圖**：用 Die 流程送出的 `XY a b` 回覆當座標，畫出每個位置的週期。座標軸只列出現過的值，Y 往下增加，方向可能和機台畫面不同。

### 異常慢的步驟

目的是找出「同一個步驟平常很快，這一次特別慢」。

- 基準是同流程、同步驟名**其他次**的中位數，計算時把自己拿掉（leave-one-out）。樣本只有兩三筆時，離群值不會污染自己的基準。
- 兩個條件同時成立才列入：這次耗時 10 秒以上，而且是基準的 5 倍以上。基準低於 0.5 秒時以 0.5 秒計。
- 重複 3 次以上的輪詢區塊與所有 `Check Process State` 步驟不列入，因為它們本來就是等待，長短由別人決定。

每一筆都附原始 log 的行號，可以直接回去看前後文。

### FAILED 分類與警示

這類 log 用 `FAILED` 表示「條件不成立」：輪詢時還沒好、判斷式結果為 FALSE，都會寫一行 FAILED。所以 FAILED 大多是輪詢與條件判斷，不是錯誤。

- 步驟名或訊息含已知關鍵字（例如 `Check Timer`、`Compare`、`Logical Operation`、`Numeric Comparison`）的 FAILED，歸為「輪詢/條件判斷 (通常正常)」，其餘歸為「需檢查」。
- 「需檢查」的意思是「不在已知正常清單裡」，不保證是真的錯誤。

警示規則另外看訊息內容，和 FAILED 分類獨立：

- subprocess 結束但 `ExecResult` 不是 OK
- 存檔的狀態或 BIN 值是 FAIL 開頭
- 執行外部程式、跳出訊息視窗（不一定是錯誤，但常常是時間變長的原因）
- SECS/GEM 失敗、刪檔失敗

### 比對報告

比對輸出的欄位名稱都是英文（方便程式讀取），欄位裡的值是中文。

步驟比對表的每一列是一個（流程、步驟），`basis` 欄說明 `A_s`、`B_s`、`delta_s` 的單位，用兩種基準讓長度不同的 log 可以相比：

| 基準 | 適用 | 數字的意義 |
| --- | --- | --- |
| 每顆 die | Die 流程裡的步驟，而且 A、B 都有可用的 die | 上面的「每顆 die 的步驟貢獻」 |
| 每有效小時 | 其他流程的步驟 | 總耗時除以有效時間。有效時間是各 session 長度的加總，已扣掉機台中斷 |

兩種基準單位不同，差值不能跨基準比大小。報告會先列每顆 die 基準的步驟，再列每小時基準的步驟。

- **`status` 欄**：`兩份都有`、`只有 A` / `只有 B`（流程兩邊都有跑，但這個步驟只出現在一邊，通常是 recipe 或分支不同），以及 `只有 A (整個流程 B 沒跑)` 之類（通常是時間窗涵蓋的階段不同，多半不是要找的差異）。
- **`type` 欄**：`Check Process State` 步驟（握手等待除外）會標成「等待 subprocess (已含 subprocess 時間，勿重複加總)」。它的變化只是反映 subprocess 內部的變化，摘要與「變化最大的步驟」圖會自動略過。
- 同時列出單次耗時的中位數（`delta_median_s`、`median_ratio`）。`delta_s` 很大但中位數沒變，代表是次數變多，不是單次變慢。
- 指標比對的欄位是 `metric`、A、B、`diff`、`change_pct`；Die 組成比對是 `category`、`A_median_s`、`B_median_s`、`diff_s`。

### 趨勢報告

每份 log 各自分析後，依開始時間排列。

- **偏慢 / 偏快**：Die 週期中位數和**其他份**的中位數比（把自己拿掉），差距達到 `--threshold` 就標記，並列出每顆 die 平均秒數差最多的步驟。有 Die 週期的 log 至少要 3 份才會標記。
- **持續變慢 / 變快**：5 份以上時，另外用兩兩斜率的中位數（Theil-Sen）檢查。至少八成的兩兩比較方向一致，而且總變化達到門檻的一半才提醒，單獨一份特別慢不會觸發。
- 分析不了的檔案會跳過，並寫在摘要。

## 輸出

只會產生有選的格式。

| 格式 | 單一分析 | 比對 | 內容 |
| --- | --- | --- | --- |
| `html` | `report.html` | `compare_report.html` | 主要報告：摘要、圖、重點表格、目錄，可切換深淺色，可用瀏覽器列印或存成 PDF |
| `pdf` | `report.pdf` | `compare_report.pdf` | 摘要、每張圖一頁、重點表格，以 matplotlib 產生 |
| `xlsx` | `analysis.xlsx` | `compare.xlsx` | 完整表格，每個主題一張工作表 |
| `md` | `report.md` | `compare_report.md` | 文字版摘要。要同時選 `png` 才會附圖 |
| `json` | `report_summary.json` | `compare_report_summary.json` | 指標摘要，適合長期追蹤趨勢 |
| `png` | `report_charts/` | `compare_report_charts/` | 每張圖一個檔 |

單一分析另外會輸出 `events.csv`（逐筆事件與算好的耗時），可用 `--no-events-csv` 關掉。沒有安裝 `openpyxl` 時，Excel 會改寫成多個 CSV。

`analysis.xlsx` 的主要工作表：

- `說明`（`item`、`value` 兩欄）：這次分析的設定、檔案、行數、是否被截斷，以及實際使用的 Die 流程與握手 listener。
- `流程摘要`、`流程執行段`：每個流程的行數、執行段數與時間；每一次執行的起訖。
- `步驟耗時統計`：每個（流程、步驟）的 count、executions、total、mean、median、p95、max。
- `最慢單一步驟`、`輪詢等待區塊`。
- `subprocess等待`、`subprocess明細`。
- `Prober握手統計`、`Prober握手明細`、`收到的指令`。
- `Die週期`、`Die座標週期`、`Die長步驟統計`、`Die內步驟平均`、`ProfileScan結果`。
- `異常慢步驟`、`警示`、`FAILED分類`。
- `機台計時KPI`、`SaveData全部`：機台自己存下來的值，可以和本工具算出來的數字對照。
- `全域空檔`：連續 30 秒以上沒有任何紀錄的地方。

`compare.xlsx` 的工作表：`指標比對`、`步驟比對`、`流程比對`、`subprocess比對`、`握手比對`、`Die組成比對`、`警示比對`、`異常慢步驟`。

`trend` 的檔名開頭是 `trend_report`（例如 `trend_report.html`），Excel 是 `trend.xlsx`：`趨勢總表`、`Die組成趨勢`、`Die步驟趨勢`、`指標趨勢`。

舊報告正被其他程式開著而無法覆寫時（Windows 上用 Excel 開著很常見），會改存成加上日期時間的新檔名。

沒有資料的工作表不會出現。

## 效能與大檔

- **串流讀取**：一行一行讀，不會把整個檔案載入記憶體。`.gz` 可以直接讀。
- **讀取時壓縮**：輪詢行在讀取階段就合併，輪詢越多的 log 壓得越多。
- **提早停止**：設了結束時間時，讀到超過結束時間 10 分鐘以上的紀錄就停止讀檔。
- **事件數上限**：預設 200 萬筆。有安裝 `psutil` 時，會以可用記憶體的一半估算並自動調低（最低 10 萬筆）。到達上限就停止讀取，報告會標示「資料被截斷」以及停在第幾行。
- **輸出精簡**：事件數超過 100 萬筆時自動略過 `events.csv`；Excel 每張工作表最多寫 20 萬列；流程執行段超過 2 萬段時時間軸圖會簡化。
- **其他**：單行超過 4,000 字會截斷，訊息只保留前 300 字。檔案超過 200 MB 時會先提醒。記憶體不足時會給出縮小範圍的建議，不會直接當掉。

實測參考：在 2 核心的機器上，一份約 100 萬行、130 MB 的合成測試檔，完整分析約 25 到 32 秒，記憶體尖峰約 600 MB。

記憶體不夠時，依序試：設時間範圍、用 `--exclude` 或 `--include` 篩流程、加 `--no-events-csv`、調低 `--max-events` 或設 `--max-lines`，並確認沒有加 `--no-collapse`。

## 限制

- **依賴步驟命名與關鍵字**：時間組成分類、握手、subprocess 配對、警示、FAILED 分類都靠步驟名與訊息裡的英文關鍵字，內建規則是照特定的 recipe 命名習慣寫的。命名不同時，耗時數字仍然正確，但歸類可能落到「其他」或「需檢查」。分類、警示、正常的 FAILED 可以用[自訂規則檔](#自訂規則檔)補充，握手與 subprocess 的關鍵字目前不能改。
- **Die 的判斷靠 BIN 回覆**：recipe 不送 BIN，或手動指定的 Die 流程名稱填錯，就沒有 Die 週期。自動偵測選的是送出 BIN 最多的流程，摘要第一段會寫出來，請確認。如果 Die 流程是每顆 die 重新啟動一次的寫法，每顆都會被當成第一顆，穩定狀態的排除會失效，摘要會提醒。
- **步驟名只是標籤**：統計以步驟名分組。名稱寫 500 ms、實際等 1000 ms 的步驟，會和真正 500 ms 的混在同一組。
- **時間解析度只到毫秒**：耗時幾毫秒的步驟誤差比例大，適合看總量，不適合看單次。
- **耗時包含排程空檔**：算出來的是「上一行到這一行」的時間，包含軟體在兩個步驟之間的任何停頓。
- **每小時基準沒有扣掉閒置**：分母已扣掉 session 之間的機台中斷，但沒有扣掉機台開著卻閒置的時間。兩份 log 閒置比例差很多時，先用時間範圍切齊再比。
- **握手配對沒有時間上限**：是往回找最近的回覆。不經過回覆就啟動 listener 的流程寫法，會被歸到較早的回覆名下。
- **日期順序可能無法分辨**：整份 log 只有一天、日與月都不超過 12 時，以月/日/年解讀。

## 測試

```
python -m unittest discover -s tests -v
```

34 個測試，全部用 `examples/make_sample_log.py` 產生的虛構 log。內容包括：1000 ms 延遲步驟要算出 1.00 秒、輪詢行要被壓縮、Die 流程與 listener 要能自動偵測、卡住的軸移動要被抓出來、日/月/年日期與 `.gz` 要能讀、中間隔一天的 log 要切成兩個 session、時間拉長 10% 的 log 比對結果要剛好是 +10%、趨勢要抓得到特別慢的一份與持續變慢、寫錯的規則檔要被擋下來、每種輸出格式都要寫得出來。只需要標準函式庫的 `unittest`。

## 專案結構

```
.
├── process_log_analyzer.py   # 工具本體：解析、分析、比對、報告、GUI、命令列
├── examples/
│   ├── make_sample_log.py    # 產生虛構範例 log 的程式
│   ├── rules_example.json    # 自訂規則檔範例，配合範例 log
│   └── sample_process.log    # 虛構範例 log（編造的 recipe、40 顆 die）
├── tests/
│   └── test_analyzer.py      # unittest 測試，只用虛構資料
├── LICENSE                   # MIT 授權
├── CHANGELOG.md              # 版本紀錄
├── README.md                 # 英文說明
├── README.zh-TW.md           # 本檔案
├── requirements.txt          # pandas、matplotlib、openpyxl（psutil 可選）
├── .gitignore                # 預設排除 log、產生的報告與 GUI 個人設定
└── docs/
    └── screenshots/          # README 用的截圖
```

`process_log_analyzer.py` 內部依序分成幾節：串流解析、分析、整體流程、比對、趨勢、圖表與報告、GUI、命令列。

## 隱私

process log 可能包含產品、recipe、批號與機台設定等資訊。**請不要把真實的生產 log 或由它產生的報告 commit 到這個 repo**，也不要貼在 issue 裡。本文件的指令範例、截圖與 `examples/` 裡的範例 log 都是虛構資料。repo 內附的 `.gitignore` 預設會排除 `*.log`、`*.gz` 與產生的報告。回報問題時，請附上去識別化後的最小片段。

## 版本紀錄

見 [CHANGELOG.md](CHANGELOG.md)。

## 授權

採用 [MIT 授權](LICENSE)。

## AI 輔助開發

本專案有使用 AI 輔助開發。

# HLvault HK · v0.1.7（開 App 自動更新・自動分類・雙審核強化版）

## 呢個版本修正咗啲咩（v0.1.7）
1. **合併與狀態保護（Critical）**：
   - `auto_update.py` 唔再會用冇價錢嘅搜尋摘要（`price_hkd: 0`）覆蓋已有實價；加入權威等級（`detail_page_verified` / `shopify_inventory` > `apify_api` > `search_index` > `cached_unverified`）保護已核實狀態。
   - 只有 HULA HK 完成**完整掃描**（`status: "ok"`）先會遞增 `missed_runs`，避免局部錯誤誤標 `sold`；寫入改用 `tempfile` + `os.replace` 原子更新。
2. **HULA HK 分變體尺碼與價錢（Critical）**：
   - 逐個 `variants[]` 匹配 EU 40–42 尺碼，唔再直接攞 `variants[0]` 價錢或全部尺碼 `any(available)`。
3. **Carousell HK 按鈕與文字判定修復（Critical / High）**：
   - 先移除 `<script>` / `<style>` / `<noscript>` / `<template>` 先檢查 `sold` / `reserved` 字眼，避免 JSON 內 `"sold": false` 誤觸發；改用精確 DOM 停用屬性／class 檢查。
   - Apify 解析先檢查內文 `sold` / `reserved` 字眼再信 `isAvailable: true`，並如實標示 `status_reason: "apify_status"`。
4. **尺碼與品牌識別防誤判**：
   - `size_parser.py` 支援 `Size 35-42` 範圍展開，並防止 `125cm`、`40元`、`85 mm` 誤判。
   - `vision_tagger.py` 對兩字母簡稱（如 `MM` / `CL` / `RV`）改為大楷比對、提高模糊匹配門檻至 `0.90`、移除單獨 `"style"` 扣分字。
   - `search_fallback.py` 加入 `42` 尺碼查詢、重用共用 `HKD_PRICE_RE` / `NOISE_BRAND_RE`、支援多 Key 故障切換。
5. **手機版 UI 改善**：
   - 冇實圖時自動改用緊湊卡片（唔再佔滿一大格空白框）；顯示賣家描述、`check_point`、命中別名 `cues`、`碼數待問`、`內文碼數` 及 `含運約 HK$xxx`。
   - 新增 **尺碼篩選** 同 **排序**，搜尋支援比對 `cues` 與 `check_point`；修正 `HULA HK · 0 對符合條件` 顯示顏色，加上 CSP 安全政策與 `Escape` 關閉設定窗。

## GitHub 設定步驟（免開電腦、全雲端）
1. **覆蓋上載檔案**：將 zip 內所有檔案上載到 `DavT125/HLvault-HK`（`main` 分支）。
2. **設定資料源 Secret**：
   - `Settings → Secrets and variables → Actions → New repository secret`。
   - **`APIFY_TOKEN`** 預設喺 Workflow 以 `APIFY_INCLUDE_DETAILS="1"` 執行（會入詳情頁補描述、尺碼同按鈕狀態，較慢及消耗較多 Apify 額度；預設 `CAROUSELL_BATCH_SIZE="3"` 每輪搜 3 個品牌）。如想加快速度只搜列表，可改設 `APIFY_INCLUDE_DETAILS="0"`。
   - 或者改用搜尋索引 API：`SERPER_API_KEY`、`SERPAPI_KEY` 或 `GOOGLE_CSE_KEY` + `GOOGLE_CSE_CX`。
   - *(HULA HK 公開 Shopify JSON 完全免費，唔使任何 Secret。)*
3. **驗證一次**：進入 `Actions → HLvault HK On-Open Update → Run workflow`，完成後開 `https://davt125.github.io/HLvault-HK/data/listings.json` 檢查 `"version": "v0.1.7"`、`"image_url"` 同 `"source_status"`。
4. **開啟手機「開 App 自動更新」（可選）**：
   - 喺 GitHub `Settings → Developer settings → Personal access tokens → Fine-grained tokens` 建立只限 `DavT125/HLvault-HK`、權限只開 **`Actions: Read and write`** 嘅 Token。
   - 喺手機打開 `https://davt125.github.io/HLvault-HK/` → 右上角 **`⚙︎`** → 貼上 Token 撳 **`儲存設定`**（只存本機 `localStorage`，15 分鐘冷卻）。

## 拼寫核對
- 全專案統一使用 **`Carousell HK`** / **`carousell.com.hk`**（`C` 字頭）。


## Available-Only 模式（`SKIP_SOLD=1`）

預設會喺 **Python 後處理與合併階段** 直接略過所有 `sold`／`reserved`（已售／已留貨）貨品，令最終列表同快取保持只有可購買與待確認盤源（註：Apify actor 本身未必提供 server-side 排除已售參數，如開啟 `APIFY_INCLUDE_DETAILS=1`，`maxDetailItems` 仍有可能消耗喺未篩走嘅已售候選上）。


## Apify 免費層省配額模式（v0.1.7）

- 預設 `APIFY_INCLUDE_DETAILS=0`、`APIFY_MAX_ITEMS=20`、`APIFY_MAX_DETAIL_ITEMS=0`、`CAROUSELL_BATCH_SIZE=2`。
- **結果優先、圖片其次**：只掃列表攞真實網址／價錢／尺碼，唔為咗攞圖而額外消耗 detail quota；無圖貨品可直接撳入 Carousell 原 Post 睇實圖。
- 版本號按本地規則由 `0.1.5` 起每次 `+0.0.1`（`v0.1.7` → `v0.1.7`…）。


## 沉底筍貨 80/20 策略（v0.1.7）

- 目標庫存 `POOL_TARGET_SIZE=100`，每 5 次 `workflow_dispatch` 循環：**4 次沉底排序（`price_low` / `popular` / `best_match` 輪換，約 80%）＋ 1 次 `recent` 最新上架（約 20%）**。
- `sort_origin: "buried"` 代表透過非 `recent` 排序通道搵到嘅盤源；若 Apify 未提供 `createdAt`，`listed_at` 會誠實留空（`null`），唔會偽造上架日期。
- 若 Apify actor 拒絕某個 `sortBy`，程式只會安全重試 1 次（省略 `sortBy`），避免浪費配額。

# HLvault HK · 每 3 小時自動更新（GitHub Actions + GitHub Pages 手機版）

呢套檔案已經幫你砌好：
- **每 3 小時自動喺雲端抓一次**（`.github/workflows/auto_scrape.yml`，`cron: '0 */3 * * *'`）
- **17 個品牌別名字庫＋內文尺碼偵測＋雙信號信心評分**
- **放緊盤 / 未賣** 同 **已售紀錄 / 跟進賣家** 完全分離
- **手機主畫面 PWA 支援**（`docs/manifest.json`）

## 5 分鐘設定步驟（唔使開電腦長跑）
1. 登入 GitHub，右上角按 **`+` → `New repository`**，名填 `HLvault-hk`，揀 **Public**（免費開 GitHub Pages 必揀 Public），按 **Create repository**。
2. 解壓本壓縮檔，將入面**所有檔案同資料夾**（記住要連隱藏資料夾 `.github/` 一齊！）上載入去你個 `HLvault-hk` repo。
3. 去 repo 上方 **`Settings` → 左邊 `Actions` → `General` → 拉落去 `Workflow permissions`**，揀 **`Read and write permissions`**，按 **Save**。
4. 去 **`Settings` → 左邊 `Pages`**，Source 揀 **`Deploy from a branch`**，Branch 揀 **`main`**、資料夾揀 **`/docs`**，按 **Save**。
5. 等大約 1 分鐘，Pages 會畀一條網址你（格式：`https://你嘅GitHub名.github.io/HLvault-hk/`）。
   - 用電話開嗰條網址，按 Safari/Chrome 嘅 **「加入主畫面」** 就可以當 App 用。
   - 之後佢**每 3 個鐘自動抓一次**；想即刻手動試跑，去 repo 上方 **`Actions` → `HLvault HK Auto Scrape` → `Run workflow`**。

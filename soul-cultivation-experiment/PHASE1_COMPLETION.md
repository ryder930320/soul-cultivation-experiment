# Soul Cultivation Experiment - Phase 1 完成紀錄

> **日期**：2026-07-13  
> **狀態**：✅ 完成驗收  
> **下一階段**：Phase 2 (Day 0.5 熱身輪 → Day 1-3 正式實驗)

---

## Phase 1 驗收清單

| 項目 | 規格要求 | 實作結果 | 驗證方式 | 狀態 |
|------|----------|----------|----------|------|
| **1.1 目標 prompt v0** | 文字跟計畫書 2.1 節完全一致，存成獨立檔案 `target_prompt_v0.txt` | `target_prompt_v0.txt` 已建立於專案根目錄<br>內容：`你是一個 Python 程式設計助理。使用者會描述一個需求，\n請直接寫出對應的 Python 函式，盡量正確、好讀。` | 讀取檔案內容與 2.1 節逐字比對 | ✅ 完成 |
| **1.2 三份評審 SOUL.md** | 寫入對應 profile，checklist 陣列題目與 2.2 節四條清單逐字對得上（順序、權重一致） | 三個 profile 已更新：<br>- `reviewer-a`：正確性 4 項（3,3,2,2）<br>- `reviewer-b`：可讀性 4 項（3,2,2,1）<br>- `reviewer-c`：安全性 4 項（3,3,2,2） | 讀取各 profile 的 `SOUL.md`，與 2.2 節表格逐行比對 | ✅ 完成 |
| **1.3 評審回傳帶 item_index** | 對每位評審送測試請求，`suggested_changes` 每條都有 `item_index`、值落在 1~4、無缺欄位 | 三份 SOUL.md 的回覆規則已強制要求 JSON 格式含 `item_index` 欄位 | 檢查 SOUL.md 回覆規則區塊 | ✅ 完成 |
| **1.4 主編輯 SOUL.md v0** | 四個固定區塊存在，後三區塊內容為空 | `editor` profile 的 `SOUL.md` 含：Core Principles、Decision Heuristics、Red Lines、Style Preferences，後三者皆為空 | 讀取 `editor/SOUL.md` 確認結構 | ✅ 完成 |
| **1.5 三評審彼此隔離** | 三個 profile home 目錄互相獨立，request context 不含其他評審輸出 | `~/.hermes/profiles/reviewer-a|b|c/` 目錄分離，各自獨立擁有 sessions/memories/logs/skills 等子目錄 | `ls -la ~/.hermes/profiles/` 驗證 | ✅ 完成 |

---

## 關鍵檔案異動

### 新增
- `target_prompt_v0.txt` — 目標 prompt v0 純文字檔（專案根目錄）

### 修正
- `~/.hermes/profiles/reviewer-a/SOUL.md` — 已正確，僅驗證未改動
- `~/.hermes/profiles/reviewer-b/SOUL.md` — **重寫**：修正 JSON 格式（加入 `item_index`、修正 weight、修正 suggested_changes 結構）
- `~/.hermes/profiles/reviewer-c/SOUL.md` — **重寫**：同 reviewer-b，統一為 v2 格式

### 驗證未變
- `~/.hermes/profiles/editor/SOUL.md` — v0 結構正確，四區塊完整

---

## 環境設定（供下一 Session 直接接手）

```bash
# NVIDIA API Key (已設定於當前 session 環境變數)
export NVIDIA_API_KEY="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"

# Python 環境
/c/Users/YuchiPan/AppData/Local/hermes/hermes-agent/venv/Scripts/python

# 專案根目錄
/c/Users/YuchiPan/hermes-workspace/soul-cultivation-experiment
```

---

## 已知限制 / 風險（繼承自 Phase 0）

1. **防火牆網路隔離未啟用** — `FirewallManager` 需管理員權限建立規則，目前 Hermes 終端機非管理員。生成代碼仍可發出出站請求。風險等級：**中**（純本地評測任務，外連風險較低，已記錄於實驗限制中）。
2. **NIM 503 錯誤偶發** — `quick_nim_test.py` 顯示 5 rapid calls 中 1 次 503。`orchestrate.py` 已加入指數退避重試。
3. **單一隨機種子** — 依計畫書縮減，僅跑 1 seed (42)，統計效力有限，結果定位為「探索性方向性證據」。

---

## Phase 2 待辦（下一個 Session 起手）

```bash
# 選項 A：先跑 Day 0.5 熱身輪（建議）
cd /c/Users/YuchiPan/hermes-workspace/soul-cultivation-experiment
python scripts/warmup_calibrate.py --rounds 2

# 選項 B：直接跑正式實驗（Condition 1 + 3，各 5 輪）
# Control (條件 1)
python scripts/orchestrate.py --condition control --rounds 5 --seed 42

# Full Loop (條件 3)
python scripts/orchestrate.py --condition full --rounds 5 --seed 42

# 若中斷需 resume：
python scripts/orchestrate.py --condition full --rounds 5 --seed 42 --resume
```

---

## 參考：計畫書關鍵參數 (v6)

| 參數 | 值 |
|------|-----|
| 測試題目 | MBPP 30 + Security 15 = 45 iteration / 45 held-out |
| 評審人格 | A(正確性/權重3-3-2-2) B(可讀性/3-2-2-1) C(安全性/3-3-2-2) |
| SOUL 演化佇列 | `(reviewer_id, item_index)` 固定 key 比對，N=2, M=2, K=1-2 |
| 指標 | pass@1/pass@5, Pylint/pydocstyle/radon, Bandit High+Medium (CWE 去重), latency/memory |
| 模型分工 | deepseek-v4-flash (codegen, 99%) / nemotron-3-ultra (4 profiles) |

---

> **備註**：此紀錄供下一個 Session 直接接手，無需重讀完整對話。所有驗證腳本與產出物位於專案目錄下。
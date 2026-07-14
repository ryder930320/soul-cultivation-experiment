# Soul Cultivation Experiment - Phase 2 完成紀錄

> **日期**：2026-07-13  
> **狀態**：✅ 完成驗收  
> **下一階段**：Phase 3 (主編輯 Agent 整合、SOUL.md 實際寫入、端到端迭代流程)

---

## Phase 2 驗收清單

| 項目 | 規格要求 | 實作結果 | 驗證方式 | 狀態 |
|------|----------|----------|----------|------|
| **2.1 佇列模組獨立成檔案** | 存在一個獨立的 `.py` 檔案（如 `soul_queue.py`），主流程用 import 呼叫，改 N/M/對照表時只需要動這個檔案 | `scripts/soul_queue.py` 獨立模組，`SoulChangeQueue` 類別可直接 import，參數 N/M/K 皆在建構子可調，對照表路徑可注入 | 讀取檔案確認、測試腳本 import 正常 | ✅ 完成 |
| **2.2 跨評審對照表已建立** | 存在一份人工定義的對照表檔案（json/yaml），列出所有視為同類的 `(reviewer_id, item_index)` 配對；表格內容經過逐條檢視（12 個項目全部看過） | `config/cross_reviewer_mapping.json`<br>- 三位評審各 4 條 checklist（共 12 條）完整列出<br>- 定義 1 對跨評審同類配對：`reviewer_a:1` (邊界情況) ↔ `reviewer_c:2` (輸入清理) | 讀取 JSON 確認結構、人工逐條對照 12 項 checklist 內容 | ✅ 完成 |
| **2.3 單元測試：同評審連續兩輪同一 item → 觸發** | 模擬 reviewer-a 對 item_index=1 連續兩輪提建議，斷言計數器=2 且該 pending item 被標記「入選」 | Test 2.3 通過：`counter=2`、`eligible=1`、`key=('reviewer_a',1)` | `python -m pytest scripts/test_soul_queue.py::test_2_3_same_reviewer_two_consecutive_rounds -v` | ✅ 完成 |
| **2.4 單元測試：只出現一次 → 不觸發** | 模擬某 item 只被提過一次，斷言計數器維持 1，不會被列入「入選」清單 | Test 2.4 通過：4 個項目皆 `counter=1`、`eligible=0` | `python -m pytest scripts/test_soul_queue.py::test_2_4_single_appearance_not_eligible -v` | ✅ 完成 |
| **2.5 單元測試：間隔超過 M 輪 → 不觸發** | 模擬同一 item 在第 1 輪和第 5 輪各被提一次（間隔 4 輪 > M=2），斷言不會觸發，即使累計次數達到 N | Test 2.5 通過：`counter=2` 但 `gap=4 > M=2` → `eligible=0` | `python -m pytest scripts/test_soul_queue.py::test_2_5_gap_exceeds_M_not_eligible -v` | ✅ 完成 |
| **2.6 單元測試：跨評審對照表生效** | 模擬 reviewer-a 的 item_index=1 與 reviewer-c 的 item_index=2（已在對照表標記同類）各被提一次，斷言兩者被合併計數為同一 pending item、計數器=2 | Test 2.6 通過：合併為 1 項 `keys=[('reviewer_a',1),('reviewer_c',2)]`、`counter=2`、`eligible=1` | `python -m pytest scripts/test_soul_queue.py::test_2_6_cross_reviewer_mapping_works -v` | ✅ 完成 |
| **2.7 單元測試：top-K 限制生效** | 模擬某一輪同時有 3 個 pending item 都達到入選門檻，K=2 時，斷言主 agent 只採納其中 2 個、第 3 個保留在佇列等下一輪 | Test 2.7 通過：3 個 eligible clusters，`max_per_round=2` → 僅回傳前 2 個，`pending=3`（第 3 個未被移除） | `python -m pytest scripts/test_soul_queue.py::test_2_7_top_k_limit -v` | ✅ 完成 |
| **2.8 單元測試：已寫入項目從佇列移除但保留記錄** | 模擬某 item 被採納寫入 SOUL.md 後，斷言佇列查不到這個 pending item，但另有一份歷史記錄檔案能查到它「哪一輪被採納」 | Test 2.8 通過：`mark_accepted` 後 `pending=0`、`history=1` 含 `accepted_round=2`、`block=Decision Heuristics`、`keys=[('reviewer_a',1)]` | `python -m pytest scripts/test_soul_queue.py::test_2_8_accepted_removed_from_queue_preserved_in_history -v` | ✅ 完成 |
| **2.9 全部單元測試可一鍵執行且全部通過** | `pytest test_soul_queue.py` 跑完顯示全部 pass，且是在沒有呼叫任何真實 LLM API 的情況下完成（用假資料/mock） | **7 passed, 0 failed** (0.08s)，全為本地資料結構測試，無任何 API 呼叫 | `python -m pytest scripts/test_soul_queue.py -v` | ✅ 完成 |

---

## 關鍵檔案異動

### 新增
- `scripts/soul_queue.py` — 獨立佇列模組（Checklist ID 比對版，無 TF-IDF/相似度計算）
- `config/cross_reviewer_mapping.json` — 跨評審對照表（人工逐條檢視 12 條 checklist 後定義）
- `scripts/test_soul_queue.py` — 完整單元測試（對應 2.3~2.8 + checkpoint 驗證）

### 修正
- 無（本階段為新增實作）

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

## 已知限制 / 風險（繼承自 Phase 0/1）

1. **防火牆網路隔離未啟用** — `FirewallManager` 需管理員權限建立規則，目前 Hermes 終端機非管理員。生成代碼仍可發出出站請求。風險等級：**中**（純本地評測任務，外連風險較低，已記錄於實驗限制中）。
2. **NIM 503 錯誤偶發** — `quick_nim_test.py` 顯示 5 rapid calls 中 1 次 503。`orchestrate.py` 已加入指數退避重試。
3. **單一隨機種子** — 依計畫書縮減，僅跑 1 seed (42)，統計效力有限，結果定位為「探索性方向性證據」。

---

## Phase 3 待辦（下一個 Session 起手）

```bash
# 進入專案目錄
cd /c/Users/YuchiPan/hermes-workspace/soul-cultivation-experiment

# 選項 A：先跑 Day 0.5 熱身輪（建議，驗證跨評審對照表是否有漏判/誤判）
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

## 參考：計畫書關鍵參數 (V6)

| 參數 | 值 |
|------|-----|
| 測試題目 | MBPP 30 + Security 15 = 45 iteration / 45 held-out |
| 評審人格 | A(正確性/權重3-3-2-2) B(可讀性/3-2-2-1) C(安全性/3-3-2-2) |
| SOUL 演化佇列 | `(reviewer_id, item_index)` 固定 key 比對，N=2, M=2, K=1-2 |
| 指標 | pass@1/pass@5, Pylint/pydocstyle/radon, Bandit High+Medium (CWE 去重), latency/memory |
| 模型分工 | deepseek-v4-flash (codegen, 99%) / nemotron-3-ultra (4 profiles) |

---

## Phase 2 實作細節摘要

### `SoulChangeQueue` 核心邏輯
```python
# Key 設計：固定 (reviewer_id, item_index) 離散有限集，無相似度計算
# 跨評審合併：從 JSON 載入 equivalence_map，雙向映射到 canonical key
# 入選條件：counter >= N (min_counter) AND round_gap <= M (max_round_gap)
# Top-K：get_eligible() 回傳前 K 個，其餘留在佇列
# 採納：mark_accepted() 移出 items，存入 accepted_history（含 accepted_round、block、all_keys）
# Checkpoint：save()/load() 含對照表重載
```

### 跨評審對照表（人工定義，實驗期間鎖定不變）
```json
{
  "cross_reviewer_pairs": [
    {
      "pair": [["reviewer_a", 1], ["reviewer_c", 2]],
      "note": "邊界情況處理 vs 輸入清理/檢查，實質重疊"
    }
  ]
}
```
未列入表格的配對一律視為不同類。

### 測試覆蓋對應表
| 測試函數 | 對應驗收項目 |
|---------|-------------|
| `test_2_3_same_reviewer_two_consecutive_rounds` | 2.3 |
| `test_2_4_single_appearance_not_eligible` | 2.4 |
| `test_2_5_gap_exceeds_M_not_eligible` | 2.5 |
| `test_2_6_cross_reviewer_mapping_works` | 2.6 |
| `test_2_7_top_k_limit` | 2.7 |
| `test_2_8_accepted_removed_from_queue_preserved_in_history` | 2.8 |
| `test_additional_checkpoint_save_load` | 2.9 (輔助驗證) |

---

> **備註**：此紀錄供下一個 Session 直接接手，無需重讀完整對話。所有驗證腳本與產出物位於專案目錄下。
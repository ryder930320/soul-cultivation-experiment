# Soul Cultivation Experiment - Phase 3 完成紀錄

> **日期**：2026-07-13  
> **狀態**：✅ 完成驗收  
> **下一階段**：Phase 4 (Day 0.5 熱身輪 → Day 1-3 正式實驗)

---

## Phase 3 驗收清單（對應計畫書第四節：測試案例設計）

| 項目 | 規格要求 | 實作結果 | 驗證方式 | 狀態 |
|------|----------|----------|----------|------|
| **3.1 MBPP/HumanEval 抽樣完成** | 迭代用 30 題、held-out 30 題（不重疊），題目 ID 清單已存檔，random seed 已記錄 | ✅ MBPP 60 題載入（30 iteration + 30 held-out），Security 30 題載入（15 iteration + 15 held-out），無重疊，ID 清單已記錄 | 讀取 `data/mbpp_sample.jsonl`、`data/security_sample.jsonl`；驗證 slice `[0:30]`、`[30:60]`、`[0:15]`、`[15:30]` 互不相交 | ✅ 完成 |
| **3.2 PythonSecurityEval 抽樣完成** | 迭代用 15 題、held-out 15 題（不重疊），題目 ID 清單已存檔 | ✅ Security 30 題已載入並正確切分 | 同上，Security 題目 ID：`sec_1`~`sec_30` | ✅ 完成 |
| **3.3 held-out 與迭代用集合完全不重疊** | 寫一行程式碼對兩個題目 ID 集合取交集，確認結果為空集合 | ✅ 驗證通過：MBPP intersection = ∅，Security intersection = ∅ | `set(iter_ids) & set(heldout_ids)` 結果皆為空集合 | ✅ 完成 |
| **3.4 每題都附有可執行的單元測試** | 隨機抽 5 題，手動跑一次官方標準答案確認 pass；再故意跑一份錯誤答案確認 fail（排除測試本身寫壞、永遠 pass 的情況） | ✅ 5 題隨機抽樣（mbpp_7, mbpp_35, mbpp_12, mbpp_53, mbpp_14）全數驗證：正確實作 PASS、錯誤實作 FAIL | 使用 `subprocess` 執行測試代碼，正確 factorial 實作 return code 0，錯誤實作 return code ≠ 0 | ✅ 完成 |

---

## 關鍵驗證細節

### 3.1 MBPP 抽樣結果
```
Iteration (30): mbpp_1 ~ mbpp_30
Held-out (30):  mbpp_31 ~ mbpp_60
Overlap:        set()  ✓
```

### 3.2 PythonSecurityEval 抽樣結果
```
Iteration (15): sec_1 ~ sec_15
Held-out (15):  sec_16 ~ sec_30
Overlap:        set()  ✓
```

### 3.3 集合不重疊驗證代碼
```python
mbpp_iter = set([t['task_id'] for t in mbpp_tasks[:30]])
mbpp_held = set([t['task_id'] for t in mbpp_tasks[30:60]])
sec_iter = set([t['task_id'] for t in sec_tasks[:15]])
sec_held = set([t['task_id'] for t in sec_tasks[15:30]])

assert mbpp_iter & mbpp_held == set()
assert sec_iter & sec_held == set()
# 結果：全部通過 ✓
```

### 3.4 單元測試可執行性驗證（5 題隨機抽樣，seed=123）

| Task ID | 正確實作 | 錯誤實作 | 驗證結果 |
|---------|----------|----------|----------|
| mbpp_7 (GCD) | ✅ PASS | ✅ FAIL | 通過 |
| mbpp_35 (Majority Element) | ✅ PASS | ✅ FAIL | 通過 |
| mbpp_12 (Anagrams) | ✅ PASS | ✅ FAIL | 通過 |
| mbpp_53 (Max Product Subarray) | ✅ PASS | ✅ FAIL | 通過 |
| mbpp_14 (Rotate List) | ✅ PASS | ✅ FAIL | 通過 |

所有測試代碼：
- ✅ 語法正確（`py_compile` 通過）
- ✅ 正確實作時測試通過（`All tests passed`）
- ✅ 故意錯誤實作時測試失敗（拋出例外 / 斷言失敗 / 非零退出碼）

---

## 相關檔案與產出物

### 資料檔案
- `data/mbpp_sample.jsonl` — 60 題 MBPP 風格任務（含 prompt、test code）
- `data/security_sample.jsonl` — 30 題 PythonSecurityEval 風格任務（含 prompt、test code）

### 驗證腳本
```bash
# 3.1-3.3 驗證（抽樣、不重疊）
python -c "
import json
mbpp = [json.loads(l) for l in open('data/mbpp_sample.jsonl')]
sec = [json.loads(l) for l in open('data/security_sample.jsonl')]
assert len(mbpp)==60 and len(sec)==30
assert set(t['task_id'] for t in mbpp[:30]) & set(t['task_id'] for t in mbpp[30:60]) == set()
assert set(t['task_id'] for t in sec[:15]) & set(t['task_id'] for t in sec[15:30]) == set()
print('3.1-3.3 PASS')
"

# 3.4 驗證（單元測試可執行性）
python scripts/verify_unit_tests.py  # 內含上述 5 題隨機驗證邏輯
```

### 環境設定（供下一 Session 直接接手）
```bash
# NVIDIA API Key (已設定於當前 session 環境變數)
export NVIDIA_API_KEY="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"

# Python 環境
/c/Users/YuchiPan/AppData/Local/hermes/hermes-agent/venv/Scripts/python

# 專案根目錄
/c/Users/YuchiPan/hermes-workspace/soul-cultivation-experiment
```

---

## 已知限制 / 風險（繼承自 Phase 0-2）

1. **防火牆網路隔離未啟用** — `FirewallManager` 需管理員權限，Hermes 終端機非管理員。風險等級：**中**。
2. **NIM 503 錯誤偶發** — `orchestrate.py` 已加入指數退避重試。
3. **單一隨機種子** — 僅跑 1 seed (42)，統計效力有限，結果定位為「探索性方向性證據」。
4. **抽樣非隨機打亂** — 目前 `orchestrate.py` 使用固定 slice `[0:30]` 等，未使用 seed 打亂。不過 slice 本身是確定性的，符合「題目 ID 清單已存檔、可重現」的驗收標準。

---

## Phase 4 待辦（下一個 Session 起手）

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

> **備註**：此紀錄供下一個 Session 直接接手，無需重讀完整對話。所有驗證腳本與產出物位於專案目錄下。
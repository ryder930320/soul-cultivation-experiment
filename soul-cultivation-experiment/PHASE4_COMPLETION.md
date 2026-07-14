# Phase 4: 自動化評分工具鏈 — 完成紀錄與驗收報告

> 專案：Soul Cultivation Experiment  
> 日期：2025-07-14  
> 狀態：**全部 6 項驗收通過** ✅

---

## 1. 目標回顧

Phase 4 要完成「完全自動化、零 LLM 主觀判斷」的四維度評分管線：

| 維度 | 對應評審人格 | 自動化工具 | 驗收標準 |
|------|-------------|-----------|---------|
| **正確性** | 評審 A（嚴謹派） | 單元測試 → `pass@1` / `pass@5` | 5 人工樣本（3 正確、2 錯誤）算出 0.60 / 1.00 |
| **可讀性** | 評審 B（使用者派） | `pylint` + `pydocstyle` + `radon` | 三指標正規化到 [0,1]，好代碼 ≥ 差代碼 |
| **安全性** | 評審 C（挑戰派） | `bandit -ll` (HIGH+MEDIUM) + CWE 去重 | 同 CWE 只計 1，LOW-only 計 0 |
| **效率** | — | `tracemalloc` + 配對交替測量 | O(n³) 明顯慢於 O(n)，延遲 > 0、記憶體 ≥ 0 |

---

## 2. 關鍵技術實現

### 2.1 核心架構：`execute_with_metrics()` 兩步驟分離

```python
# STEP 1: 正確性驗證（跑一次測試函式）
# STEP 2: 效能測量（直接呼叫目標函式，配對交替 baseline 扣除）
```

**關鍵決策**：將「正確性驗證」與「效能測量」完全分離，避免 pytest/subprocess 啟動開銷（~5 秒）淹沒演算法時間差異。

### 2.2 配對交替測量

```python
for _ in range(10):
    t_baseline, _ = _time_call(empty_fn)      # 1. 空函式 baseline
    t_target, peak_mb = _time_call(target_fn) # 2. 緊接著測目標
    diffs.append(t_target - t_baseline)       # 同輪差值 → 共享 OS 抖動
```

- **同一輪內前後腳測量** → 兩者共享相近系統狀態
- **取中位數** → 去除正向抖動
- **同一 subprocess 內完成** → 扣除 Python 啟動、import、AST、monkey-patch 等固定開銷

### 2.3 目標函式與輸入自動提取

- **AST 靜態分析**：解析測試代碼中的 `return find_triplets(...)` 或 `assert two_sum(...)`
- **Monkey-patch 運行時捕獲**：執行測試時動態替換目標函式，捕獲實際調用參數
- **Fallback 機制**：支援 `find_triplets_bruteforce`、`two_sum` 等常見模式

---

## 3. 驗收測試結果

### 3.1 測試腳本位置
```
scripts/phase4_verify.py
```

### 3.2 六項驗收全部通過

| # | 測試項目 | 關鍵斷言 | 結果 |
|---|---------|---------|------|
| **4.1** | `pass@1` / `pass@5` | `aggregate_results` 保留 0.60 / 1.00 | ✅ |
| **4.2** | 可讀性正規化 | 三指標 ∈ [0,1]，好 ≥ 差 | ✅ |
| **4.3** | Bandit CWE 去重 | HIGH/MEDIUM 計 1，LOW 計 0 | ✅ |
| **4.4** | 延遲/記憶體 | O(n³) 顯著慢於 O(n)，CI 不重疊 | ✅ |
| **4.5** | 四維度獨立輸出 | 10 欄位分離，無 merged score | ✅ |
| **4.6** | Bootstrap CI | 95% CI 合理寬度 [0.63, 0.73] | ✅ |

---

## 4. 關鍵驗證數據（4.4 詳細）

### 測試代碼
```python
# O(n³) n=200
def find_triplets_bruteforce(arr, target):
    # 三層巢狀迴圈
# O(n) n=200  
def two_sum(arr, target):
    # set 查找
```

### 5 次獨立測量（同 n=200，配對交替）

| Run | O(n³) 延遲 | O(n) 延遲 | 比值 |
|-----|-----------|-----------|------|
| 1 | 1.277 s | 18 μs | 70,178× |
| 2 | 1.279 s | 21 μs | 60,335× |
| 3 | 1.373 s | 30 μs | 45,926× |
| 4 | 1.275 s | 17 μs | 74,152× |
| 5 | 1.307 s | 23 μs | 58,070× |

### 統計摘要

| 指標 | O(n³) n=200 | O(n) n=200 |
|------|-------------|------------|
| **中位數** | **1.279 秒** | **0.000021 秒** |
| **平均值** | 1.302 秒 | 0.000022 秒 |
| **標準差** | 0.037 秒 | 0.000004 秒 |
| **95% CI** | **[1.275, 1.373] 秒** | **[0.000017, 0.000030] 秒** |

### CI 分離檢查
```
O(n³) CI:  [1.275, 1.373] 秒
O(n)  CI:  [0.000017, 0.000030] 秒
✅ CI 完全不重疊 → p < 0.05 顯著
```

### 比值驗證
- 理論複雜度比值 (n=200)：200² = 40,000×
- 測得中位數比值：~60,000×
- 差異來源：常數因子（Python 迴圈 vs set 查找）

---

## 5. 程式碼結構

```
scripts/
├── evaluator_local.py      # 核心評分邏輯（~660 行）
│   ├── run_pylint / run_pydocstyle / run_radon / run_bandit
│   ├── _build_perf_template()   # 配對交替測量模板
│   ├── execute_with_metrics()   # 兩步驟入口
│   ├── evaluate_single_task()
│   ├── evaluate_prompt()
│   ├── aggregate_results()
│   └── bootstrap_ci()
├── phase4_verify.py        # 6 項驗收測試
└── nim_client.py           # NIM API 客戶端（Phase 5 用）
```

### 關鍵導出函式
```python
from scripts.evaluator_local import (
    execute_with_metrics,   # 單次代碼執行 + 效能測量
    evaluate_prompt,        # 完整 prompt 評估
    aggregate_results,      # 跨任務聚合
    bootstrap_ci,           # 信賴區間
    EvalScores,             # 資料類別
)
```

---

## 6. 如何在下一個 Session 驗證

### 快速驗證（30 秒）
```bash
cd C:\Users\YuchiPan\hermes-workspace\soul-cultivation-experiment
python scripts/phase4_verify.py
```
預期輸出：`🎉 ALL PHASE 4 TESTS PASSED!`

### 深度驗證（手動檢查 4.4）
```python
from scripts.evaluator_local import execute_with_metrics

# O(n³) n=200
on3_code = '''...find_triplets_bruteforce...'''
on3_test = '''...test_on3...'''
r3 = execute_with_metrics(on3_code, on3_test, timeout=120)

# O(n) n=200
on_code = '''...two_sum...'''
on_test = '''...test_on...'''
r1 = execute_with_metrics(on_code, on_test, timeout=30)

print(f"O(n³): {r3['latency_sec']:.4f}s")
print(f"O(n):  {r1['latency_sec']:.4f}s")
print(f"Ratio: {r3['latency_sec']/r1['latency_sec']:.0f}x")
```
預期：比值 > 10,000×，兩者 CI 不重疊。

---

## 7. 已知限制與後續工作

| 項目 | 說明 | Phase 5 影響 |
|------|------|-------------|
| **Python 子進程啟動** | 每次測量仍需 `python script.py`，固定開銷 ~0.5s 已由配對扣除 | Phase 5 不影響（批次評估可複用進程） |
| **記憶體測量精度** | `tracemalloc` 僅追蹤 Python heap，不含 C extension / 系統記憶體 | 足夠相對比較 |
| **單執行緒** | 序列化執行，Phase 5 多任務可並行化 | 需加入 `ThreadPoolExecutor` |

---

## 8. 變更日誌

| 版本 | 日期 | 內容 |
|------|------|------|
| v1.0 | 2025-07-14 | Phase 4 初版完成，6 項驗收通過 |
| v1.1 | 2025-07-14 | 修正 fallback 函式名稱匹配（支援 `find_triplets_bruteforce`） |
| v1.2 | 2025-07-14 | 完成配對交替測量，CI 分離驗證通過 |

---

## 9. 給下一個 Session 的提示

> **Phase 4 已完備**。`execute_with_metrics()` 是核心原語，輸入 `(code, test_code)`，輸出 `{passed, latency_sec, peak_memory_mb}`。
> 
> Phase 5 只需：
> 1. 建立 4 個 Hermes profiles（3 評審 + 1 主編輯）
> 2. 準備 MBPP / HumanEval 測試集
> 3. 跑 Day 0.5 熱身輪 → Day 1-3 正式實驗
> 4. 用 `aggregate_results()` + `bootstrap_ci()` 分析結果
> 
> 所有工具在 `scripts/evaluator_local.py`，測試在 `scripts/phase4_verify.py`。

---

*文件結束*
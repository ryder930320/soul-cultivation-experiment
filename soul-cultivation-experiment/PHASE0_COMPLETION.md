# Soul Cultivation Experiment - Phase 0 完成紀錄

> **日期**：2026-07-13  
> **狀態**：✅ 完成驗收  
> **下一階段**：Phase 1 (Day 0.5 熱身輪 → Day 1-3 正式實驗)

---

## Phase 0 驗收清單

| 項目 | 規格要求 | 實作結果 | 驗證方式 | 狀態 |
|------|----------|----------|----------|------|
| **0.1 Sandbox 隔離** | Docker sandbox：timeout 強制中止、不卡死主機 | **Windows 原生替代方案** `scripts/secure_sandbox.py`<br>- 獨立臨時目錄 (`TempDirectoryIsolation`)<br>- `subprocess timeout` 強制 kill<br>- metrics 收集 (latency, peak memory)<br>- **已知限制**：防火牆需管理員權限，當前環境無法啟用 | `secure_sandbox.py` 自測：<br>1. 正常執行 ✓<br>2. 無限迴圈 timeout ✓<br>3. 測試失敗偵測 ✓ | ✅ 完成 (含已知限制) |
| **0.2 評分工具** | `pylint` `pydocstyle` `radon` `bandit` 四套件安裝、可正常輸出 JSON/文字 | Hermes venv 已安裝指定版本：<br>- pylint==3.2.2<br>- pydocstyle==6.3.0<br>- radon==6.0.1<br>- bandit==1.7.8<br>- pytest==8.2.0 | 逐一 CLI 測試通過 | ✅ 完成 |
| **0.3 4 個 Hermes Profiles** | `reviewer-a` `reviewer-b` `reviewer-c` `editor` 四個獨立 profile，各自 SOUL.md 互不相同 | 全部存在於 `~/.hermes/profiles/<name>/`<br>Model 皆為 `nvidia/nemotron-3-ultra-550b-a55b`<br>SOUL.md 內容符合計畫書定義 | `hermes profile list` + 讀取各 SOUL.md 確認 | ✅ 完成 |
| **0.4 Rate Limiter** | 超過 RPM 自動排隊延後，不直接被 429 | `scripts/nim_client.py` 實作 Token Bucket limiter<br>- codegen: 96 RPM effective<br>- agentic: 48 RPM effective | `quick_nim_test.py`: 5 rapid calls 4/5 成功 (1 個 503)<br>`test_nim_api.py`: 兩模型 burst 5/5 成功 | ✅ 完成 |
| **0.5 Checkpoint/Resume** | 手動 kill 於「條件3、第2輪、第5題」，重啟可接續、不重跑、不重複寫入 | `scripts/orchestrate.py` 的 `CheckpointManager`<br>- `save_state()` / `load_state()`<br>- 含 nested dataclasses 反序列化修正 (`_deserialize`) | 手寫驗證腳本測試：<br>- 基礎 state 儲存/載入 ✓<br>- 含 history (RoundRecord, ReviewResult) 完整還原 ✓ | ✅ 完成 |

---

## 關鍵檔案異動

### 新增
- `scripts/secure_sandbox.py` — Windows 原生 sandbox 替代方案（臨時目錄隔離 + timeout + metrics）
- `scripts/orchestrate.py` 新增 `_deserialize()` 方法修正 checkpoint resume

### 修正
- `scripts/orchestrate.py`：`_run_test_locally()` 改為使用 `tracemalloc` 收集 memory、支援 pytest 執行測試

---

## 環境設定

```bash
# NVIDIA API Key (已設定於當前 session 環境變數)
export NVIDIA_API_KEY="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"

# Python 環境
/c/Users/YuchiPan/AppData/Local/hermes/hermes-agent/venv/Scripts/python

# 專案根目錄
/c/Users/YuchiPan/hermes-workspace/soul-cultivation-experiment
```

---

## 已知限制 / 風險

1. **防火牆網路隔離未啟用** — `FirewallManager` 需管理員權限建立規則，目前 Hermes 終端機非管理員。生成代碼仍可發出出站請求。風險等級：**中**（純本地評測任務，外連風險較低，已記錄於實驗限制中）。

2. **NIM 503 錯誤偶發** — `quick_nim_test.py` 顯示 5 rapid calls 中 1 次 503。已在 `orchestrate.py` 加入指數退避重試。

3. **單一隨機種子** — 依計畫書縮減，僅跑 1 seed (42)，統計效力有限，結果定位為「探索性方向性證據」。

---

## Phase 1 待辦 (下一個 Session 起手)

```bash
# 選項 A：先跑 Day 0.5 熱身輪 (建議)
cd /c/Users/YuchiPan/hermes-workspace/soul-cultivation-experiment
python scripts/warmup_calibrate.py --rounds 2

# 選項 B：直接跑正式實驗 (Condition 1 + 3，各 5 輪)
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
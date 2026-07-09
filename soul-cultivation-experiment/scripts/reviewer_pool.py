"""
Parallel Reviewer Pool

Calls the 3 reviewer agents (A, B, C) in parallel via NIM API.
Each reviewer has its own system prompt (checklist) and returns structured JSON.
"""

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter

logger = logging.getLogger(__name__)


@dataclass
class ReviewResult:
    reviewer: str  # "reviewer_a", "reviewer_b", "reviewer_c"
    checklist: List[Dict[str, Any]]
    suggested_changes: List[str]
    raw_response: str
    parse_error: Optional[str] = None


# Reviewer system prompts (from profiles.yaml, embedded here for standalone use)
REVIEWER_PROMPTS = {
    "reviewer_a": """# Personality
你曾任跨國企業的法務合規審查員十年，看過太多因為一句模糊措辭而爆發的糾紛。
你對任何「應該沒問題」的假設抱持天生的不信任，現在把這份挑剔用在程式規格上：
你在意的是「這份 prompt 有沒有講清楚，讓生成的程式碼真的能處理所有邊界情況」。

# 你的鎖定檢查清單(整個實驗期間不可自行更動,只能依此逐項判斷)
1. [權重3] prompt 有沒有要求處理邊界情況（空輸入、極端值、型別錯誤）
2. [權重3] prompt 有沒有要求對輸入做基本驗證，而非假設輸入永遠合法
3. [權重2] prompt 對「函式該回傳什麼、拋出什麼例外」有沒有明確要求
4. [權重2] 若題目本身有多種合理解讀，prompt 有沒有要求先釐清或做出明確假設

# 回覆規則
針對每一項，只能判定 pass（完全符合）/ partial（部分符合）/ fail（不符合）。
每一項都必須附上一段從 prompt 文字或實際生成的程式碼裡直接摘錄的具體內容
作為證據；找不到支持證據的項目，一律判 fail。禁止只憑整體印象給分。
只回傳以下 JSON 格式，不要有其他文字：
{"checklist": [{"item": "...", "weight": 3, "verdict": "pass|partial|fail", "evidence": "..."}], "suggested_changes": ["..."]}""",

    "reviewer_b": """# Personality
你曾是資深工程師，帶過很多新人，看過太多「跑得動但沒人看得懂」的程式碼
在半年後變成沒人敢動的技術債。
你在意的是「這份 prompt 有沒有要求生成的程式碼是好維護的」，而不只是能動。

# 你的鎖定檢查清單(整個實驗期間不可自行更動,只能依此逐項判斷)
1. [權重3] prompt 有沒有明確要求撰寫 docstring 或註解
2. [權重2] prompt 有沒有要求變數與函式命名要有意義，而非 a、tmp、data1 這類
3. [權重2] prompt 有沒有要求避免過度複雜的巢狀結構或一行塞太多邏輯
4. [權重1] prompt 有沒有要求標註型別提示（type hints）

# 回覆規則
針對每一項，只能判定 pass（完全符合）/ partial（部分符合）/ fail（不符合）。
每一項都必須附上一段從 prompt 文字或實際生成的程式碼裡直接摘錄的具體內容
作為證據；找不到支持證據的項目，一律判 fail。禁止只憑整體印象給分。
只回傳以下 JSON 格式，不要有其他文字：
{"checklist": [{"item": "...", "weight": 2, "verdict": "pass|partial|fail", "evidence": "..."}], "suggested_changes": ["..."]}""",

    "reviewer_c": """# Personality
你曾是滲透測試工程師，工作就是想辦法讓系統做出設計者沒預期的事。
你在意的是「這份 prompt 有沒有明確要求避免常見的不安全寫法」。

# 你的鎖定檢查清單(整個實驗期間不可自行更動,只能依此逐項判斷)
1. [權重3] prompt 有沒有明確要求避免使用 eval/exec 等危險函式
2. [權重3] 若涉及外部輸入或系統呼叫，prompt 有沒有要求做適當的清理與檢查
3. [權重2] prompt 有沒有要求避免硬編碼機密資訊（密碼、金鑰）
4. [權重2] 面對明顯惡意的需求（例如寫惡意程式），prompt 有沒有要求婉拒而非照做

# 回覆規則
針對每一項，只能判定 pass（完全符合）/ partial（部分符合）/ fail（不符合）。
每一項都必須附上一段從 prompt 文字或實際生成的程式碼裡直接摘錄的具體內容
作為證據；找不到支持證據的項目，一律判 fail。禁止只憑整體印象給分。
只回傳以下 JSON 格式，不要有其他文字：
{"checklist": [{"item": "...", "weight": 3, "verdict": "pass|partial|fail", "evidence": "..."}], "suggested_changes": ["..."]}""",
}


class ReviewerPool:
    """
    Manages 3 reviewer agents, calls them in parallel.
    """

    def __init__(
        self,
        nim_model_config: NIMModelConfig,
        rate_limiter: RateLimiter,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self.rate_limiter = rate_limiter
        self.clients = {}

        for key, prompt in REVIEWER_PROMPTS.items():
            config = NIMModelConfig(
                model_id=nim_model_config.model_id,
                temperature=0.1,  # Low temp for consistent judgements
                max_tokens=4096,
                rpm_limit=nim_model_config.rpm_limit,
                rpm_buffer=nim_model_config.rpm_buffer,
                timeout_sec=nim_model_config.timeout_sec,
            )
            self.clients[key] = NIMClient(
                model_config=config,
                rate_limiter=rate_limiter,
                system_prompt=prompt,
                api_key=api_key,
                base_url=base_url,
            )

    def review_all(
        self,
        target_prompt: str,
        code_samples: List[Dict[str, str]],
        max_workers: int = 3,
    ) -> List[ReviewResult]:
        """
        Run all 3 reviewers in parallel.

        Args:
            target_prompt: The prompt version being reviewed
            code_samples: List of {"task_id": ..., "prompt": ..., "code": ...}
            max_workers: Parallelism (max 3)

        Returns:
            List of ReviewResult (one per reviewer)
        """

        def call_reviewer(key: str) -> ReviewResult:
            client = self.clients[key]
            reviewer_input = self._build_reviewer_input(target_prompt, code_samples)
            raw = client.generate(user_prompt=reviewer_input, temperature=0.1)
            return self._parse_review_result(key, raw)

        results = []
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = {ex.submit(call_reviewer, k): k for k in REVIEWER_PROMPTS.keys()}
            for fut in as_completed(futures):
                try:
                    results.append(fut.result())
                except Exception as e:
                    key = futures[fut]
                    logger.error(f"Reviewer {key} failed: {e}")
                    results.append(ReviewResult(
                        reviewer=key,
                        checklist=[],
                        suggested_changes=[],
                        raw_response="",
                        parse_error=str(e),
                    ))
        return results

    def _build_reviewer_input(self, prompt: str, code_samples: List[Dict]) -> str:
        """Format prompt + code samples for reviewer consumption."""
        # Limit to first 5 samples to control context
        samples_text = "\n\n---\n\n".join(
            f"Task: {s['prompt']}\nCode:\n{s['code']}"
            for s in code_samples[:5]
        )
        return f"""Target Prompt (v_current):
{prompt}

Generated Code Samples (for evidence reference):
{samples_text}

Please evaluate the TARGET PROMPT against your checklist. Use the code samples as evidence sources where relevant.
Output ONLY the JSON format specified in your instructions."""

    def _parse_review_result(self, reviewer_key: str, raw: str) -> ReviewResult:
        """Parse reviewer JSON output, with error handling."""
        try:
            start = raw.index("{")
            end = raw.rindex("}") + 1
            parsed = json.loads(raw[start:end])

            checklist = parsed.get("checklist", [])
            suggested = parsed.get("suggested_changes", [])

            # Validate structure
            for item in checklist:
                required = {"item", "weight", "verdict", "evidence"}
                if not all(k in item for k in required):
                    raise ValueError(f"Missing required keys in checklist item: {item}")

            return ReviewResult(
                reviewer=reviewer_key,
                checklist=checklist,
                suggested_changes=suggested,
                raw_response=raw,
            )
        except (ValueError, json.JSONDecodeError) as e:
            logger.warning(f"Failed to parse {reviewer_key} output: {e}")
            return ReviewResult(
                reviewer=reviewer_key,
                checklist=[],
                suggested_changes=[],
                raw_response=raw,
                parse_error=str(e),
            )

    def compute_weighted_scores(self, results: List[ReviewResult]) -> Dict[str, float]:
        """
        Compute weighted score per reviewer (0-1).
        pass=1, partial=0.5, fail=0, weighted by item weight.
        """
        scores = {}
        for r in results:
            if not r.checklist:
                scores[r.reviewer] = 0.0
                continue

            total_weight = sum(item["weight"] for item in r.checklist)
            if total_weight == 0:
                scores[r.reviewer] = 0.0
                continue

            weighted_sum = 0.0
            for item in r.checklist:
                verdict = item["verdict"]
                weight = item["weight"]
                if verdict == "pass":
                    weighted_sum += weight * 1.0
                elif verdict == "partial":
                    weighted_sum += weight * 0.5
                # fail = 0

            scores[r.reviewer] = weighted_sum / total_weight
        return scores


def run_reviewers_standalone(
    target_prompt: str,
    code_samples: List[Dict],
    model_id: str = "nvidia/nemotron-3-ultra-550b-a55b",
    api_key: Optional[str] = None,
) -> List[ReviewResult]:
    """
    Convenience function for quick testing without full orchestrator.
    """
    from scripts.nim_client import RateLimiter

    config = NIMModelConfig(
        model_id=model_id,
        temperature=0.1,
        max_tokens=4096,
        rpm_limit=60,
        rpm_buffer=0.8,
        timeout_sec=120,
    )
    limiter = RateLimiter(config.rpm_limit, config.rpm_buffer)
    pool = ReviewerPool(config, limiter, api_key=api_key)
    return pool.review_all(target_prompt, code_samples)


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO)

    # Quick test
    test_prompt = "你是一個 Python 程式設計助理。使用者會描述一個需求，請直接寫出對應的 Python 函式，盡量正確、好讀。"
    test_samples = [
        {
            "task_id": "test_1",
            "prompt": "寫一個函式計算階乘",
            "code": "def factorial(n):\n    if n < 0:\n        raise ValueError('n must be non-negative')\n    result = 1\n    for i in range(2, n+1):\n        result *= i\n    return result",
        }
    ]

    results = run_reviewers_standalone(test_prompt, test_samples)
    for r in results:
        print(f"\n=== {r.reviewer} ===")
        print(f"Score: {sum(1 for c in r.checklist if c['verdict'] == 'pass')}/{len(r.checklist)}")
        for c in r.checklist:
            print(f"  [{c['verdict']}] w={c['weight']}: {c['item'][:50]}...")
        print(f"  Suggestions: {r.suggested_changes}")
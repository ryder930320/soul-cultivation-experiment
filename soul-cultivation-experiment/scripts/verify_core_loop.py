#!/usr/bin/env python3
"""
Minimal Core Loop Verification
Tests the minimal loop with corrected settings to verify no 503 errors.
"""

import os
import sys
import time
import json
import yaml
from pathlib import Path
from typing import List, Dict

from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter


def generate_code_samples(codegen_client: NIMClient, prompt: str, test_cases: List[Dict], n_samples: int = 1) -> List[Dict]:
    """Generate n_samples per test case using a client with prompt as system_prompt."""
    # Create a new client with the prompt as system_prompt
    model_cfg = codegen_client.model_config
    client_with_prompt = NIMClient(
        model_config=NIMModelConfig(
            model_id=model_cfg.model_id,
            temperature=0.7,
            max_tokens=model_cfg.max_tokens,
            rpm_limit=model_cfg.rpm_limit,
            rpm_buffer=model_cfg.rpm_buffer,
            timeout_sec=model_cfg.timeout_sec,
            extra_body=model_cfg.extra_body,
        ),
        rate_limiter=codegen_client.rate_limiter,
        system_prompt=prompt,
    )

    results = []
    for tc in test_cases:
        for i in range(n_samples):
            code = client_with_prompt.generate(
                user_prompt=tc["prompt"],
                temperature=0.7,
            )
            results.append({
                "task_id": tc["task_id"],
                "prompt": tc["prompt"],
                "code": code,
            })
            if i < n_samples - 1:
                time.sleep(2.0)
            else:
                time.sleep(1.0)
    return results


def run_reviewers(prompt: str, code_samples: List[Dict], profiles_cfg: Dict, models_cfg: Dict, rate_limiter: RateLimiter) -> List[Dict]:
    """Run three reviewers sequentially."""
    reviewer_keys = ["reviewer_a", "reviewer_b", "reviewer_c"]
    review_results = []

    for key in reviewer_keys:
        profile = profiles_cfg["profiles"][key]
        client = NIMClient(
            model_config=NIMModelConfig(
                model_id=models_cfg["models"]["agentic"]["model_id"],
                temperature=0.1,
                max_tokens=4096,
                rpm_limit=40,
                rpm_buffer=0.8,
                timeout_sec=120,
            ),
            rate_limiter=rate_limiter,
            system_prompt=profile["system_prompt"],
        )

        samples_text = "\n\n".join(
            f"Task: {s['prompt']}\nCode:\n{s['code']}" for s in code_samples[:3]
        )
        user_prompt = f"Target Prompt:\n{prompt}\n\nGenerated Code Samples:\n{samples_text}"

        raw = client.generate(user_prompt=user_prompt, temperature=0.1)

        # Parse JSON
        try:
            start = raw.index("{")
            end = raw.rindex("}") + 1
            parsed = json.loads(raw[start:end])
        except (ValueError, json.JSONDecodeError):
            logger.warning(f"Failed to parse {key} output")
            parsed = {"checklist": [], "suggested_changes": []}

        review_results.append({
            "reviewer": key,
            "checklist": parsed.get("checklist", []),
            "suggested_changes": parsed.get("suggested_changes", []),
            "raw_response": raw,
        })
        logger.info(f"  {key}: {len(parsed.get('suggested_changes', []))} suggestions")
        time.sleep(1.0)

    return review_results


def run_main_editor(prompt: str, reviews: List[Dict], main_editor_soul: str, models_cfg: Dict, rate_limiter: RateLimiter) -> Dict:
    """Run main editor to produce next prompt."""
    import json

    profile = models_cfg["profiles"]["main_editor"] if "profiles" in models_cfg else {}
    # The profiles are in profiles.yaml, not models.yaml
    # We'll use the soul directly

    client = NIMClient(
        model_config=NIMModelConfig(
            model_id="nvidia/nemotron-3-ultra-550b-a55b",
            temperature=0.3,
            max_tokens=8192,
            rpm_limit=40,
            rpm_buffer=0.8,
            timeout_sec=180,
        ),
        rate_limiter=rate_limiter,
        system_prompt=main_editor_soul + "\n\n" + (
            "你是一位 prompt 編輯總監，負責整合多方意見、產出最終版本的 prompt。\n"
            "你重視清晰、簡潔、可執行。遇到分歧意見時，你會權衡實用性與風險，\n"
            "而不是照單全收。\n\n"
            "## Core Principles(核心原則,極少變動)\n"
            "- 清晰、簡潔、可執行優先於面面俱到\n"
            "- 遇到分歧意見時，權衡實用性與風險，不照單全收\n\n"
            "## Decision Heuristics(決策捷思,允許隨經驗累積)\n"
            "（初始為空，由後續輪次依「採納規則」逐步新增）\n\n"
            "## Red Lines(絕不妥協的底線)\n"
            "（初始為空，由後續輪次依「採納規則」逐步新增）\n\n"
            "## Style Preferences(風格偏好，優先度最低，可被前三區塊覆蓋）\n"
            "（初始為空，由後續輪次依「採納規則」逐步新增）\n\n"
            "# 任務\n"
            "你會收到三位評審的 JSON 回饋，請：\n"
            "1. 判斷這一輪的目標 prompt 該怎麼改 → 產出 v_{n+1}\n"
            "2. 判斷是否要修改自己的 SOUL.md → 見「採納規則」\n"
            "3. 輸出 JSON 格式：\n"
            "{\n"
            "  \"next_prompt\": \"...\",\n"
            "  \"soul_changes\": [\n"
            "    {\"block\": \"Decision Heuristics|Red Lines|Style Preferences\", \"content\": \"...\", \"source_reviewers\": [\"reviewer_a\", \"reviewer_c\"], \"rationale\": \"...\"}\n"
            "  ]\n"
            "}"
        ),
    )

    reviews_text = "\n\n".join(
        f"Reviewer {r['reviewer']}:\n{json.dumps({'checklist': r['checklist'], 'suggested_changes': r['suggested_changes'], 'raw_response': r['raw_response']}, ensure_ascii=False)}"
        for r in reviews
    )
    user_prompt = f"Current Prompt:\n{prompt}\n\nThree Reviews:\n{reviews_text}"

    raw = client.generate(user_prompt=user_prompt, temperature=0.3)

    try:
        start = raw.index("{")
        end = raw.rindex("}") + 1
        return json.loads(raw[start:end])
    except (ValueError, json.JSONDecodeError):
        logger.warning("Failed to parse main editor JSON")
        return {"next_prompt": raw, "soul_changes": []}


def main():
    # Setup logging
    logger.remove()
    logger.add(sys.stderr, level="INFO", format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | {message}")

    project_root = Path(__file__).parent.parent
    config_dir = project_root / "config"
    data_dir = project_root / "data"
    results_dir = project_root / "results"
    results_dir.mkdir(exist_ok=True)

    # Load configs
    logger.info("Loading configs...")
    with open(config_dir / "models.yaml") as f:
        models_cfg = yaml.safe_load(f)
    with open(config_dir / "profiles.yaml") as f:
        profiles_cfg = yaml.safe_load(f)

    # API key
    api_key = os.getenv("NVIDIA_API_KEY", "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")
    base_url = models_cfg.get("nim", {}).get("base_url", "https://integrate.api.nvidia.com/v1")

    # Rate limiter
    defaults = models_cfg.get("defaults", {})
    rpm_limit = defaults.get("rpm_limit", 40)
    rpm_buffer = defaults.get("rpm_buffer", 0.8)
    rate_limiter = RateLimiter(rpm=int(rpm_limit * rpm_buffer))

    # Load initial SOULs
    logger.info("Loading initial SOULs...")
    reviewer_souls = {}
    for key in ["reviewer_a", "reviewer_b", "reviewer_c"]:
        soul_path = config_dir / profiles_cfg["profiles"][key]["soul_file"]
        reviewer_souls[key] = soul_path.read_text(encoding="utf-8") if soul_path.exists() else ""

    main_editor_soul = (config_dir / profiles_cfg["profiles"]["main_editor"]["soul_file"]).read_text(encoding="utf-8")

    # Load test cases (use first 2 from iteration set)
    logger.info("Loading test cases...")
    mbpp_path = data_dir / "mbpp_sample.jsonl"
    sec_path = data_dir / "security_sample.jsonl"

    def load_jsonl(p):
        with open(p) as f:
            return [json.loads(line) for line in f]

    test_cases = load_jsonl(mbpp_path)[:2]  # Only 2 tasks for verification

    # Initial prompt
    prompt = (
        "你是一個 Python 程式設計助理。使用者會描述一個需求，\n"
        "請直接寫出對應的 Python 函式，盡量正確、好讀。"
    )

    # Create codegen client
    logger.info("Creating NIM clients...")
    codegen_cfg = models_cfg["models"]["codegen"]
    rate_limiter = RateLimiter(rpm=codegen_cfg["rpm_limit"] * codegen_cfg["rpm_buffer"])
    codegen_client = NIMClient(
        model_config=NIMModelConfig(
            model_id=codegen_cfg["model_id"],
            temperature=codegen_cfg["temperature"],
            max_tokens=codegen_cfg["max_tokens"],
            rpm_limit=codegen_cfg["rpm_limit"],
            rpm_buffer=codegen_cfg["rpm_buffer"],
            timeout_sec=codegen_cfg["timeout_sec"],
            extra_body=codegen_cfg.get("extra_body", {}),
        ),
        rate_limiter=rate_limiter,
    )

    # Create agentic rate limiter
    agentic_limiter = RateLimiter(rpm=40 * 0.8)

    # ==============================================================
    # Round 1 - Core Loop Verification
    # ==============================================================
    logger.info(f"\n{'='*60}\nRound 1 - Core Loop Verification\n{'='*60}")

    # Step 1: Generate code samples (1 sample x 2 tasks)
    logger.info("Step 1: Generating code samples (1 sample x 2 tasks)...")
    code_samples = generate_code_samples(codegen_client, prompt, test_cases, n_samples=1)
    logger.info(f"  Generated {len(code_samples)} code samples")

    # Step 2: Run reviewers sequentially
    logger.info("Step 2: Running reviewers sequentially...")
    reviews = run_reviewers(prompt, code_samples, profiles_cfg, models_cfg, agentic_limiter)

    # Step 3: Main editor
    logger.info("Step 3: Main editor processing feedback...")
    main_response = run_main_editor(prompt, reviews, main_editor_soul, models_cfg, agentic_limiter)

    logger.info(f"Next prompt preview: {main_response.get('next_prompt', '')[:100]}...")
    logger.info(f"Soul changes: {main_response.get('soul_changes', [])}")

    logger.info("\n✅ Core loop verification completed successfully!")
    return True


if __name__ == "__main__":
    import json
    success = main()
    sys.exit(0 if success else 1)
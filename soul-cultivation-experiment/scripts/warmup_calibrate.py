#!/usr/bin/env python3
"""
Ultra-conservative warmup calibration for NIM free tier (48 concurrent limit).
"""

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Dict, List

import yaml

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter
from scripts.soul_queue import SoulChangeQueue, calibrate_threshold
from scripts.orchestrate import ReviewResult

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def load_configs(config_dir: Path):
    with open(config_dir / "models.yaml", encoding="utf-8") as f:
        models_cfg = yaml.safe_load(f)
    with open(config_dir / "profiles.yaml", encoding="utf-8") as f:
        profiles_cfg = yaml.safe_load(f)
    return models_cfg, profiles_cfg


def create_clients(models_cfg):
    """Create NIM clients with conservative settings."""
    agentic_cfg = NIMModelConfig(
        model_id=models_cfg["models"]["agentic"]["model_id"],
        temperature=models_cfg["models"]["agentic"]["temperature"],
        max_tokens=models_cfg["models"]["agentic"]["max_tokens"],
        rpm_limit=models_cfg["models"]["agentic"]["rpm_limit"],
        rpm_buffer=models_cfg["models"]["agentic"]["rpm_buffer"],
        timeout_sec=models_cfg["models"]["agentic"]["timeout_sec"],
        extra_body=models_cfg["models"]["agentic"].get("extra_body", {}),
    )
    agentic_limiter = RateLimiter(agentic_cfg.rpm_limit, agentic_cfg.rpm_buffer)

    codegen_cfg = NIMModelConfig(
        model_id=models_cfg["models"]["codegen"]["model_id"],
        temperature=models_cfg["models"]["codegen"]["temperature"],
        max_tokens=models_cfg["models"]["codegen"]["max_tokens"],
        rpm_limit=models_cfg["models"]["codegen"]["rpm_limit"],
        rpm_buffer=models_cfg["models"]["codegen"]["rpm_buffer"],
        timeout_sec=models_cfg["models"]["codegen"]["timeout_sec"],
        extra_body=models_cfg["models"]["codegen"].get("extra_body", {}),
    )
    codegen_limiter = RateLimiter(codegen_cfg.rpm_limit, codegen_cfg.rpm_buffer)

    return {
        "agentic": NIMClient(agentic_cfg, agentic_limiter),
        "codegen": NIMClient(codegen_cfg, codegen_limiter),
    }


def load_test_cases(data_dir: Path):
    import json
    mbpp_path = data_dir / "mbpp_sample.jsonl"
    sec_path = data_dir / "security_sample.jsonl"

    def load(p):
        with open(p) as f:
            return [json.loads(line) for line in f]

    return {
        "iteration": load(mbpp_path)[:30] + load(sec_path)[:15],
        "heldout": load(mbpp_path)[30:60] + load(sec_path)[15:30],
    }


def call_model(client: NIMClient, user_prompt: str, temperature: float) -> str:
    """Single call with NO retry on 503 (fail fast)."""
    try:
        return client.generate(user_prompt=user_prompt, temperature=temperature)
    except Exception as e:
        if "503" in str(e) or "InternalServerError" in type(e).__name__:
            logger.warning(f"503/500 hit, failing fast: {e}")
            raise RuntimeError("NIM capacity exhausted (503)") from e
        raise


def run_warmup_round(
    round_num: int,
    prompt: str,
    clients: Dict,
    profiles_cfg: Dict,
    test_cases: List[Dict],
) -> List[ReviewResult]:
    logger.info(f"\n{'='*60}\nWarmup Round {round_num}\n{'='*60}")

    # 1. Generate code samples - MINIMAL: 2 tasks x 2 samples = 4 calls
    logger.info("Generating code samples (2 tasks x 2 samples)...")
    code_samples = []
    codegen_client = NIMClient(
        model_config=NIMModelConfig(
            model_id=clients["codegen"].model_config.model_id,
            temperature=0.7,
            max_tokens=clients["codegen"].model_config.max_tokens,
            rpm_limit=clients["codegen"].model_config.rpm_limit,
            rpm_buffer=clients["codegen"].model_config.rpm_buffer,
            timeout_sec=clients["codegen"].model_config.timeout_sec,
            extra_body=clients["codegen"].model_config.extra_body,
        ),
        rate_limiter=RateLimiter(
            rpm=clients["codegen"].model_config.rpm_limit,
            buffer=clients["codegen"].model_config.rpm_buffer,
        ),
        system_prompt=prompt,
    )

    for tc in test_cases[:2]:  # Only 2 tasks
        for _ in range(2):  # Only 2 samples each
            code = call_model(codegen_client, tc["prompt"], 0.7)
            code_samples.append({
                "task_id": tc["task_id"],
                "prompt": tc["prompt"],
                "code": code,
            })
            time.sleep(2.0)  # Long delay between calls

    # 2. Run three reviewers SEQUENTIALLY with long delays
    logger.info("Running reviewers sequentially...")
    review_results = []

    for key in ["reviewer_a", "reviewer_b", "reviewer_c"]:
        profile = profiles_cfg["profiles"][key]
        client = NIMClient(
            model_config=NIMModelConfig(
                model_id=clients["agentic"].model_config.model_id,
                temperature=0.1,
                max_tokens=clients["agentic"].model_config.max_tokens,
                rpm_limit=clients["agentic"].model_config.rpm_limit,
                rpm_buffer=clients["agentic"].model_config.rpm_buffer,
                timeout_sec=clients["agentic"].model_config.timeout_sec,
            ),
            rate_limiter=RateLimiter(
                rpm=clients["agentic"].model_config.rpm_limit,
                buffer=clients["agentic"].model_config.rpm_buffer,
            ),
            system_prompt=profile["system_prompt"],
        )

        samples_text = "\n\n".join(
            f"Task: {s['prompt']}\nCode:\n{s['code']}" for s in code_samples[:2]
        )
        user_prompt = f"Target Prompt:\n{prompt}\n\nGenerated Code Samples:\n{samples_text}"

        raw = call_model(client, user_prompt, 0.1)

        try:
            start = raw.index("{")
            end = raw.rindex("}") + 1
            parsed = json.loads(raw[start:end])
        except (ValueError, json.JSONDecodeError):
            logger.warning(f"Failed to parse {key} output")
            review_results.append(ReviewResult(
                reviewer=key, checklist=[], suggested_changes=[], raw_response=raw))
            time.sleep(3.0)
            continue

        review_results.append(ReviewResult(
            reviewer=key,
            checklist=parsed.get("checklist", []),
            suggested_changes=parsed.get("suggested_changes", []),
            raw_response=raw,
        ))
        logger.info(f"  {key}: {len(parsed.get('suggested_changes', []))} suggestions")
        time.sleep(3.0)  # Long delay between reviewers

    # Collect suggestions
    all_suggestions = []
    for r in review_results:
        for change in r.suggested_changes:
            all_suggestions.append((r.reviewer, change))

    logger.info(f"\nCollected {len(all_suggestions)} total suggestions:")
    for reviewer, change in all_suggestions:
        logger.info(f"  [{reviewer}] {change}")

    return review_results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config-dir", type=Path, default=Path("../config"))
    parser.add_argument("--data-dir", type=Path, default=Path("../data"))
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()

    logger.info("=== Ultra-Conservative Warmup Calibration ===")
    logger.info(f"Config: {args.config_dir}, Data: {args.data_dir}, Rounds: {args.rounds}")

    models_cfg, profiles_cfg = load_configs(args.config_dir)
    clients = create_clients(models_cfg)
    test_cases = load_test_cases(args.data_dir)

    initial_prompt = (
        "你是一個 Python 程式設計助理。使用者會描述一個需求，\n"
        "請直接寫出對應的 Python 函式，盡量正確、好讀。"
    )

    all_suggestions = []
    for round_num in range(1, args.rounds + 1):
        reviews = run_warmup_round(round_num, initial_prompt, clients, profiles_cfg, test_cases["iteration"])
        for r in reviews:
            all_suggestions.extend(r.suggested_changes)

    logger.info(f"\n{'='*60}")
    logger.info("TF-IDF THRESHOLD CALIBRATION")
    logger.info(f"{'='*60}")
    logger.info(f"Total suggestions: {len(all_suggestions)}")

    if len(all_suggestions) < 2:
        logger.warning("Too few suggestions, using default 0.6")
        selected = 0.6
    else:
        selected = calibrate_threshold(SoulChangeQueue(), all_suggestions, thresholds=[0.5, 0.6, 0.7])

    logger.info(f"\n✅ Selected threshold: {selected}")
    logger.info(f"Update config: similarity_threshold = {selected}")

    output = {"threshold": selected, "num_suggestions": len(all_suggestions), "suggestions": all_suggestions}
    with open(args.config_dir / "calibration_result.json", "w") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    logger.info(f"Saved to {args.config_dir}/calibration_result.json")


if __name__ == "__main__":
    import argparse
    import time
    import json
    from scripts.soul_queue import SoulChangeQueue
    main()
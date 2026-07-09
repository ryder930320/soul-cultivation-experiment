"""
Warmup Calibration Script

Runs 1-2 rounds of Condition 3 (full loop) to collect real suggested_changes
from all three reviewers, then calibrates the TF-IDF similarity threshold
by showing cluster results at 0.5, 0.6, 0.7 for human selection.

This implements the calibration step from Design Doc Section 3.1.
"""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Dict, List

import yaml

# Add parent to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter
from scripts.soul_queue import SoulChangeQueue, calibrate_threshold
from scripts.orchestrate import ExperimentOrchestrator, ExperimentState, RoundRecord, ReviewResult

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def load_configs(config_dir: Path):
    """Load models.yaml and profiles.yaml."""
    with open(config_dir / "models.yaml") as f:
        models_cfg = yaml.safe_load(f)
    with open(config_dir / "profiles.yaml") as f:
        profiles_cfg = yaml.safe_load(f)
    return models_cfg, profiles_cfg


def create_clients(models_cfg):
    """Create NIM clients for agentic and codegen models."""
    nim_cfg = models_cfg["nim"]

    # Agentic model (reviewers + main editor)
    agentic_cfg = NIMModelConfig(
        model_id=nim_cfg["models"]["agentic"],
        temperature=nim_cfg["agentic"]["temperature"],
        max_tokens=nim_cfg["agentic"]["max_tokens"],
        rpm_limit=nim_cfg["agentic"]["rpm_limit"],
        rpm_buffer=nim_cfg["agentic"]["rpm_buffer"],
        timeout_sec=nim_cfg["agentic"]["timeout_sec"],
        extra_body=nim_cfg["agentic"].get("extra_body", {}),
    )
    agentic_limiter = RateLimiter(agentic_cfg.rpm_limit, agentic_cfg.rpm_buffer)

    # Codegen model
    codegen_cfg = NIMModelConfig(
        model_id=nim_cfg["models"]["codegen"],
        temperature=nim_cfg["codegen"]["temperature"],
        max_tokens=nim_cfg["codegen"]["max_tokens"],
        rpm_limit=nim_cfg["codegen"]["rpm_limit"],
        rpm_buffer=nim_cfg["codegen"]["rpm_buffer"],
        timeout_sec=nim_cfg["codegen"]["timeout_sec"],
        extra_body=nim_cfg["codegen"].get("extra_body", {}),
    )
    codegen_limiter = RateLimiter(codegen_cfg.rpm_limit, codegen_cfg.rpm_buffer)

    return {
        "agentic": NIMClient(agentic_cfg, agentic_limiter),
        "codegen": NIMClient(codegen_cfg, codegen_limiter),
    }


def load_test_cases(data_dir: Path):
    """Load MBPP + SecurityEval samples."""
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


def run_warmup_round(
    round_num: int,
    prompt: str,
    clients: Dict,
    profiles_cfg: Dict,
    test_cases: List[Dict],
) -> List[ReviewResult]:
    """Run one warmup round: generate samples → 3 reviewers → collect suggestions."""
    logger.info(f"\n{'='*60}\nWarmup Round {round_num}\n{'='*60}")

    # 1. Generate code samples for reviewers to inspect
    logger.info("Generating code samples...")
    code_samples = []
    for tc in test_cases[:5]:  # Limit to 5 tasks for warmup
        for _ in range(3):
            code = clients["codegen"].generate(
                system_prompt=prompt,
                user_prompt=tc["prompt"],
                temperature=0.7,
            )
            code_samples.append({
                "task_id": tc["task_id"],
                "prompt": tc["prompt"],
                "code": code,
            })

    # 2. Run three reviewers in parallel
    logger.info("Running reviewers...")
    from concurrent.futures import ThreadPoolExecutor, as_completed

    reviewer_keys = ["reviewer_a", "reviewer_b", "reviewer_c"]

    def call_reviewer(key: str):
        profile = profiles_cfg["profiles"][key]
        client = NIMClient(
            clients["agentic"].model_config,
            clients["agentic"].rate_limiter,
            system_prompt=profile["system_prompt"],
        )
        # Build reviewer input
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
            return ReviewResult(
                reviewer=key,
                checklist=[],
                suggested_changes=[],
                raw_response=raw,
            )

        return ReviewResult(
            reviewer=key,
            checklist=parsed.get("checklist", []),
            suggested_changes=parsed.get("suggested_changes", []),
            raw_response=raw,
        )

    review_results = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        futures = {ex.submit(call_reviewer, k): k for k in reviewer_keys}
        for fut in as_completed(futures):
            review_results.append(fut.result())

    # 3. Print all suggested_changes for calibration
    all_suggestions = []
    for r in review_results:
        for change in r.suggested_changes:
            all_suggestions.append((r.reviewer, change))

    logger.info(f"\nCollected {len(all_suggestions)} total suggestions:")
    for reviewer, change in all_suggestions:
        logger.info(f"  [{reviewer}] {change}")

    return review_results


def main():
    parser = argparse.ArgumentParser(description="Warmup calibration for Soul Cultivation Experiment")
    parser.add_argument("--config-dir", type=Path, default=Path("../config"))
    parser.add_argument("--data-dir", type=Path, default=Path("../data"))
    parser.add_argument("--rounds", type=int, default=2, help="Warmup rounds (1-2)")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    logger.info("=== Soul Cultivation Warmup Calibration ===")
    logger.info(f"Config: {args.config_dir}")
    logger.info(f"Data: {args.data_dir}")
    logger.info(f"Rounds: {args.rounds}")

    # Load configs
    models_cfg, profiles_cfg = load_configs(args.config_dir)

    # Create clients
    clients = create_clients(models_cfg)

    # Load test cases
    test_cases = load_test_cases(args.data_dir)

    # Initial prompt
    initial_prompt = (
        "你是一個 Python 程式設計助理。使用者會描述一個需求，\n"
        "請直接寫出對應的 Python 函式，盡量正確、好讀。"
    )

    # Run warmup rounds
    all_warmup_suggestions = []

    for round_num in range(1, args.rounds + 1):
        reviews = run_warmup_round(
            round_num=round_num,
            prompt=initial_prompt,
            clients=clients,
            profiles_cfg=profiles_cfg,
            test_cases=test_cases["iteration"],
        )
        for r in reviews:
            for change in r.suggested_changes:
                all_warmup_suggestions.append(change)

    # Calibration
    logger.info(f"\n{'='*60}")
    logger.info("TF-IDF THRESHOLD CALIBRATION")
    logger.info(f"{'='*60}")
    logger.info(f"Total suggestions collected: {len(all_warmup_suggestions)}")

    if len(all_warmup_suggestions) < 2:
        logger.warning("Too few suggestions for calibration. Using default 0.6")
        return

    # Run calibration
    selected = calibrate_threshold(
        SoulChangeQueue(),  # dummy queue, just uses static method
        all_warmup_suggestions,
        thresholds=[0.5, 0.6, 0.7],
    )

    logger.info(f"\n✅ Calibration complete. Selected threshold: {selected}")
    logger.info(f"Update config: similarity_threshold = {selected}")

    # Save for reference
    output = {
        "threshold": selected,
        "num_suggestions": len(all_warmup_suggestions),
        "suggestions": all_warmup_suggestions,
    }
    with open(args.config_dir / "calibration_result.json", "w") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    logger.info(f"Saved calibration result to {args.config_dir}/calibration_result.json")


if __name__ == "__main__":
    main()
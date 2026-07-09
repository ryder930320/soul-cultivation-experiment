#!/usr/bin/env python3
"""
Ad-hoc verification script for Soul Cultivation Experiment.
Run: python scripts/verify_adhoc.py
"""

import json
import sys
import yaml
from pathlib import Path

# Add parent to path
sys.path.insert(0, str(Path(__file__).parent.parent))


def test_imports():
    """Test all modules can be imported."""
    print("Testing imports...")
    
    from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter, RateLimitError
    print("  ✓ nim_client")
    
    from scripts.soul_queue import SoulChangeQueue, PendingChange, calibrate_threshold
    print("  ✓ soul_queue")
    
    from scripts.evaluator import evaluate_prompt, EvalScores, parse_pylint_output, parse_bandit_output, evaluate_single_sample
    print("  ✓ evaluator")
    
    from scripts.reviewer_pool import ReviewerPool, ReviewResult, run_reviewers_standalone
    print("  ✓ reviewer_pool")
    
    from scripts.orchestrate import ExperimentOrchestrator, ExperimentState, RoundRecord, ReviewResult as OR_ReviewResult, CheckpointManager
    print("  ✓ orchestrate")
    
    from scripts.warmup_calibrate import load_configs, create_clients, load_test_cases, run_warmup_round, main
    print("  ✓ warmup_calibrate")


def test_configs():
    """Test config files load correctly."""
    print("Testing configs...")
    config_dir = Path(__file__).parent.parent / "config"
    
    with open(config_dir / "models.yaml") as f:
        models = yaml.safe_load(f)
    assert "models" in models or "nim" in models
    print("  ✓ models.yaml")
    
    with open(config_dir / "profiles.yaml") as f:
        profiles = yaml.safe_load(f)
    assert "profiles" in profiles
    assert len(profiles["profiles"]) == 4
    print("  ✓ profiles.yaml (4 profiles)")


def test_data():
    """Test data files load correctly."""
    print("Testing data...")
    data_dir = Path(__file__).parent.parent / "data"
    
    mbpp = []
    with open(data_dir / "mbpp_sample.jsonl") as f:
        for line in f:
            mbpp.append(json.loads(line.strip()))
    assert len(mbpp) == 60
    print(f"  ✓ mbpp_sample.jsonl ({len(mbpp)} tasks)")
    
    sec = []
    with open(data_dir / "security_sample.jsonl") as f:
        for line in f:
            sec.append(json.loads(line.strip()))
    assert len(sec) == 30
    print(f"  ✓ security_sample.jsonl ({len(sec)} tasks)")


def test_soul_queue():
    """Test SoulChangeQueue basic functionality."""
    print("Testing SoulChangeQueue...")
    from scripts.soul_queue import SoulChangeQueue
    
    queue = SoulChangeQueue(similarity_threshold=0.6, min_counter=2, max_round_gap=2)
    
    # Round 1
    queue.add_suggestions(
        ["Require input validation", "Add type hints", "Handle empty list case"],
        ["reviewer_a", "reviewer_b", "reviewer_a"],
        round_num=1
    )
    
    # Round 2
    queue.add_suggestions(
        ["Add input validation for all params", "Use type hints everywhere"],
        ["reviewer_c", "reviewer_b"],
        round_num=2
    )
    
    eligible = queue.get_eligible(current_round=2)
    print(f"  Eligible items: {len(eligible)}")
    for item in eligible:
        print(f"    - [{item.counter}x] {item.text[:50]}... (reviewers: {item.source_reviewers})")
    
    assert len(eligible) >= 1
    print("  ✓ SoulChangeQueue basic flow")


def test_rate_limiter():
    """Test rate limiter."""
    print("Testing RateLimiter...")
    from scripts.nim_client import RateLimiter
    import time
    
    limiter = RateLimiter(rpm=60, buffer=0.8)  # 48 RPM = 0.8 req/sec
    start = time.time()
    for i in range(5):
        limiter.wait_if_needed()
    elapsed = time.time() - start
    print(f"  5 requests took {elapsed:.2f}s (expected ~0-0.5s for first 5)")
    print("  ✓ RateLimiter basic flow")


def test_nim_client_structure():
    """Test NIMClient can be instantiated."""
    print("Testing NIMClient structure...")
    from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter
    
    config = NIMModelConfig(
        model_id="test/model",
        temperature=0.7,
        max_tokens=100,
        rpm_limit=60,
        rpm_buffer=0.8,
        timeout_sec=30,
    )
    limiter = RateLimiter(config.rpm_limit, config.rpm_buffer)
    
    # Should fail on missing API key (expected)
    try:
        client = NIMClient(config, limiter, system_prompt="test")
        print("  ✗ Should have raised on missing API key")
        assert False
    except ValueError as e:
        if "NVIDIA_API_KEY" in str(e):
            print("  ✓ Correctly requires NVIDIA_API_KEY")
        else:
            raise


def main():
    print("=" * 60)
    print("Soul Cultivation Experiment - Ad-hoc Verification")
    print("=" * 60)
    
    try:
        test_imports()
        test_configs()
        test_data()
        test_soul_queue()
        test_rate_limiter()
        test_nim_client_structure()
    except Exception as e:
        print(f"\n❌ VERIFICATION FAILED: {e}")
        import traceback
        traceback.print_exc()
        return 1
    
    print("\n" + "=" * 60)
    print("✅ ALL AD-HOC CHECKS PASSED")
    print("=" * 60)
    print("\nNext steps (require Docker + NVIDIA_API_KEY):")
    print("  docker build -t soul-cultivation-sandbox .")
    print("  python scripts/warmup_calibrate.py --rounds 2")
    print("  python scripts/orchestrate.py --condition full --rounds 5")
    return 0


if __name__ == "__main__":
    sys.exit(main())
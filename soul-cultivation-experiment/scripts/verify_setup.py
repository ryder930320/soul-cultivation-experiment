#!/usr/bin/env python
"""
Quick verification script to test the experiment setup.
Run this after: pip install -r requirements.txt
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

def test_imports():
    """Test all modules can be imported."""
    print("Testing imports...")
    
    try:
        from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter, RateLimitError
        print("  ✓ nim_client")
    except Exception as e:
        print(f"  ✗ nim_client: {e}")
        return False

    try:
        from scripts.soul_queue import SoulChangeQueue, PendingChange, calibrate_threshold
        print("  ✓ soul_queue")
    except Exception as e:
        print(f"  ✗ soul_queue: {e}")
        return False

    try:
        from scripts.evaluator import evaluate_prompt, EvalScores, parse_pylint_output, parse_bandit_output, evaluate_single_sample
        print("  ✓ evaluator")
    except Exception as e:
        print(f"  ✗ evaluator: {e}")
        return False

    try:
        from scripts.reviewer_pool import ReviewerPool, ReviewResult, run_reviewers_standalone
        print("  ✓ reviewer_pool")
    except Exception as e:
        print(f"  ✗ reviewer_pool: {e}")
        return False

    try:
        from scripts.orchestrate import ExperimentOrchestrator, ExperimentState, RoundRecord, ReviewResult, CheckpointManager
        print("  ✓ orchestrate")
    except Exception as e:
        print(f"  ✗ orchestrate: {e}")
        return False

    try:
        from scripts.warmup_calibrate import main as warmup_main
        print("  ✓ warmup_calibrate")
    except Exception as e:
        print(f"  ✗ warmup_calibrate: {e}")
        return False

    return True


def test_configs():
    """Test config files load correctly."""
    print("\nTesting configs...")
    
    import yaml
    
    config_dir = Path(__file__).parent.parent / "config"
    
    try:
        with open(config_dir / "models.yaml") as f:
            models = yaml.safe_load(f)
        assert "models" in models or "nim" in models
        print("  ✓ models.yaml")
    except Exception as e:
        print(f"  ✗ models.yaml: {e}")
        return False

    try:
        with open(config_dir / "profiles.yaml") as f:
            profiles = yaml.safe_load(f)
        assert "profiles" in profiles
        assert len(profiles["profiles"]) == 4
        print("  ✓ profiles.yaml")
    except Exception as e:
        print(f"  ✗ profiles.yaml: {e}")
        return False

    return True


def test_data():
    """Test data files load correctly."""
    print("\nTesting data...")
    
    data_dir = Path(__file__).parent.parent / "data"
    
    try:
        import json
        mbpp = []
        with open(data_dir / "mbpp_sample.jsonl") as f:
            for line in f:
                mbpp.append(json.loads(line))
        assert len(mbpp) == 60
        print(f"  ✓ mbpp_sample.jsonl ({len(mbpp)} tasks)")
    except Exception as e:
        print(f"  ✗ mbpp_sample.jsonl: {e}")
        return False

    try:
        sec = []
        with open(data_dir / "security_sample.jsonl") as f:
            for line in f:
                sec.append(json.loads(line))
        assert len(sec) == 30
        print(f"  ✓ security_sample.jsonl ({len(sec)} tasks)")
    except Exception as e:
        print(f"  ✗ security_sample.jsonl: {e}")
        return False

    return True


def test_soul_queue():
    """Test soul queue basic functionality."""
    print("\nTesting SoulChangeQueue...")
    
    from scripts.soul_queue import SoulChangeQueue
    
    queue = SoulChangeQueue(similarity_threshold=0.6, min_counter=2, max_round_gap=2)
    
    # Add suggestions from different reviewers across rounds
    queue.add_suggestions(
        ["Require input validation", "Add type hints", "Handle empty list case"],
        ["reviewer_a", "reviewer_b", "reviewer_a"],
        round_num=1
    )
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
    return True


def test_rate_limiter():
    """Test rate limiter."""
    print("\nTesting RateLimiter...")
    
    from scripts.nim_client import RateLimiter
    import time
    
    # 60 RPM with 80% buffer = 48 RPM = 0.8 req/sec
    limiter = RateLimiter(rpm=60, buffer=0.8)
    
    start = time.time()
    for i in range(5):
        limiter.wait_if_needed()
    elapsed = time.time() - start
    
    # 5 requests at 0.8/sec should take ~6.25 seconds
    # But first few are instant (bucket starts full)
    print(f"  5 requests took {elapsed:.2f}s (expected ~0-0.5s for first 5)")
    print("  ✓ RateLimiter basic flow")
    return True


def main():
    print("=" * 60)
    print("Soul Cultivation Experiment - Setup Verification")
    print("=" * 60)
    
    all_ok = True
    all_ok &= test_imports()
    all_ok &= test_configs()
    all_ok &= test_data()
    all_ok &= test_soul_queue()
    all_ok &= test_rate_limiter()
    
    print("\n" + "=" * 60)
    if all_ok:
        print("✅ ALL TESTS PASSED - Ready to run experiment!")
        print("\nNext steps:")
        print("  1. Set NVIDIA_API_KEY environment variable")
        print("  2. Build Docker sandbox: docker build -t soul-cultivation-sandbox .")
        print("  3. Run warmup calibration: python scripts/warmup_calibrate.py --rounds 2")
        print("  4. Run full experiment: python scripts/orchestrate.py --condition full --rounds 5")
    else:
        print("❌ SOME TESTS FAILED - Check errors above")
    print("=" * 60)
    
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
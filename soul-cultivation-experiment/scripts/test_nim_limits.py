#!/usr/bin/env python3
"""
NIM API Rate Limit Tester
Tests actual throughput and 503 behavior for NIM free tier.
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter


def test_nim_throughput():
    """Test NIM API throughput and limits."""
    api_key = os.getenv("NVIDIA_API_KEY")
    if not api_key:
        print("ERROR: NVIDIA_API_KEY not set")
        return

    print("=" * 60)
    print("NIM API Throughput Test")
    print("=" * 60)

    # Test both models
    models = [
        ("deepseek-ai/deepseek-v4-flash", 120, "CodeGen"),
        ("nvidia/nemotron-3-ultra-550b-a55b", 60, "Agentic"),
    ]

    for model_id, rpm_limit, name in models:
        print(f"\n--- Testing {name}: {model_id} ---")
        print(f"Configured RPM: {rpm_limit} (buffer 0.8 = {rpm_limit * 0.8:.0f} effective)")

        config = NIMModelConfig(
            model_id=model_id,
            temperature=0.7 if "deepseek" in model_id else 0.3,
            max_tokens=100,
            rpm_limit=rpm_limit,
            rpm_buffer=0.8,
            timeout_sec=30,
        )
        limiter = RateLimiter(config.rpm_limit, config.rpm_buffer)
        client = NIMClient(config, limiter, system_prompt="You are a helpful assistant.")

        # Test 1: Single call latency
        print("\n1. Single call latency test...")
        start = time.time()
        try:
            resp = client.generate(user_prompt="Say 'OK' in one word.", temperature=0.1)
            elapsed = time.time() - start
            print(f"   ✓ Success: {elapsed:.2f}s - {resp[:50]}")
        except Exception as e:
            print(f"   ✗ Failed: {type(e).__name__}: {e}")
            continue

        # Test 2: Burst test - rapid sequential calls
        print("\n2. Burst test (10 rapid calls)...")
        burst_success = 0
        burst_503 = 0
        for i in range(10):
            try:
                resp = client.generate(user_prompt=f"Count: {i}", temperature=0.1)
                burst_success += 1
            except Exception as e:
                if "503" in str(e):
                    burst_503 += 1
                print(f"   Call {i+1}: {type(e).__name__}")
            time.sleep(0.1)  # tiny delay
        print(f"   Success: {burst_success}/10, 503s: {burst_503}")

        # Test 3: Sustained rate test - respect rate limiter
        print("\n3. Sustained rate test (30 calls respecting limiter)...")
        sustained_success = 0
        sustained_503 = 0
        start = time.time()
        for i in range(30):
            try:
                resp = client.generate(user_prompt=f"Item {i}", temperature=0.1)
                sustained_success += 1
            except Exception as e:
                if "503" in str(e):
                    sustained_503 += 1
                else:
                    print(f"   Call {i+1}: {type(e).__name__}: {e}")
            # Rate limiter should handle pacing
        elapsed = time.time() - start
        effective_rpm = sustained_success / elapsed * 60
        print(f"   Success: {sustained_success}/30, 503s: {sustained_503}")
        print(f"   Time: {elapsed:.1f}s, Effective RPM: {effective_rpm:.1f}")

        # Test 4: Verify rate limiter behavior
        print("\n4. Rate limiter token bucket test...")
        tokens_start = limiter.tokens
        limiter.wait_if_needed()
        tokens_after = limiter.tokens
        print(f"   Tokens before: {tokens_start:.1f}, after: {tokens_after:.1f}")

    print("\n" + "=" * 60)
    print("Test complete")
    print("=" * 60)


if __name__ == "__main__":
    test_nim_throughput()
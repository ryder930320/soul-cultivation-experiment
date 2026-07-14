#!/usr/bin/env python3
"""
Quick NVIDIA NIM API health check - tests both models with minimal calls.
Run this to diagnose 503/429/401 issues.
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter


def test_model(model_id: str, rpm: int, name: str, temperature: float = 0.7, max_tokens: int = 100):
    """Test a single model with a simple prompt."""
    print(f"\n{'='*60}")
    print(f"Testing {name}: {model_id}")
    print(f"RPM limit: {rpm} (buffer 0.8 = {rpm * 0.8:.0f} RPM effective)")
    print(f"{'='*60}")
    
    config = NIMModelConfig(
        model_id=model_id,
        temperature=temperature,
        max_tokens=max_tokens,
        rpm_limit=rpm,
        rpm_buffer=0.8,
        timeout_sec=60,
    )
    limiter = RateLimiter(config.rpm_limit, config.rpm_buffer)
    
    client = NIMClient(config, limiter, system_prompt="You are a helpful assistant.")
    
    # Test 1: Single call
    print("\n1. Single call test...")
    start = time.time()
    try:
        resp = client.generate(user_prompt="Say 'OK' in one word.")
        elapsed = time.time() - start
        print(f"   ✓ Success ({elapsed:.2f}s): {resp[:80]}")
    except Exception as e:
        print(f"   ✗ Failed: {type(e).__name__}: {e}")
        return False
    
    # Test 2: Burst test (5 rapid calls)
    print("\n2. Burst test (5 rapid calls)...")
    successes = 0
    for i in range(5):
        try:
            resp = client.generate(user_prompt=f"Count: {i}")
            print(f"   Call {i+1}: ✓ ({resp[:40]})")
            successes += 1
        except Exception as e:
            print(f"   Call {i+1}: ✗ {type(e).__name__}: {e}")
        time.sleep(0.5)  # Small delay between calls
    
    print(f"   Result: {successes}/5 succeeded")
    return successes > 0


def main():
    print("NVIDIA NIM API Health Check")
    print(f"API Key set: {'Yes' if os.getenv('NVIDIA_API_KEY') else 'NO - set NVIDIA_API_KEY'}")
    
    if not os.getenv('NVIDIA_API_KEY'):
        print("ERROR: NVIDIA_API_KEY not set in environment")
        return 1
    
    # Test both models
    results = []
    
    # deepseek-v4-flash (codegen) - higher RPM
    results.append(("deepseek-v4-flash", test_model(
        "deepseek-ai/deepseek-v4-flash", 120, "CodeGen (deepseek-v4-flash)", 0.7, 100
    )))
    
    # nemotron-3-ultra (agentic) - lower RPM
    results.append(("nemotron-3-ultra", test_model(
        "nvidia/nemotron-3-ultra-550b-a55b", 60, "Agentic (nemotron-3-ultra)", 0.3, 100
    )))
    
    # Summary
    print(f"\n{'='*60}")
    print("SUMMARY")
    print(f"{'='*60}")
    for name, ok in results:
        status = "✓ OK" if ok else "✗ FAILED"
        print(f"  {name}: {status}")
    
    if all(ok for _, ok in results):
        print("\nAll models accessible!")
        return 0
    else:
        print("\nSome models failed - check NIM status / quota / API key")
        return 1


if __name__ == "__main__":
    sys.exit(main())
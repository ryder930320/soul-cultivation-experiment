#!/usr/bin/env python3
"""
Quick NIM API Test - minimal version
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter

def quick_test():
    api_key = os.getenv("NVIDIA_API_KEY")
    if not api_key:
        print("ERROR: NVIDIA_API_KEY not set")
        return

    print("Quick NIM API Test")
    print("=" * 50)

    # Test just deepseek (codegen)
    config = NIMModelConfig(
        model_id="deepseek-ai/deepseek-v4-flash",
        temperature=0.7,
        max_tokens=50,
        rpm_limit=120,
        rpm_buffer=0.8,
        timeout_sec=30,
    )
    limiter = RateLimiter(config.rpm_limit, config.rpm_buffer)
    client = NIMClient(config, limiter, system_prompt="You are a helpful assistant.")

    print("Testing deepseek-v4-flash...")

    # Single call
    start = time.time()
    try:
        resp = client.generate(user_prompt="Say OK", temperature=0.1)
        print(f"✓ Single call: {time.time()-start:.2f}s")
    except Exception as e:
        print(f"✗ Single call failed: {e}")
        return

    # 5 rapid calls
    print("\n5 rapid calls:")
    success = 0
    for i in range(5):
        try:
            client.generate(user_prompt=f"Count {i}", temperature=0.1)
            success += 1
            print(f"  {i+1}: OK")
        except Exception as e:
            print(f"  {i+1}: FAIL - {type(e).__name__}")
        time.sleep(0.5)

    print(f"\nResult: {success}/5 successful")

if __name__ == "__main__":
    quick_test()
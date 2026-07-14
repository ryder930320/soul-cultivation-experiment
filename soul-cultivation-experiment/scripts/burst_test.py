#!/usr/bin/env python3
"""
NIM API Burst Test - find the 503 threshold
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter


def burst_test():
    api_key = os.getenv("NVIDIA_API_KEY")
    if not api_key:
        print("ERROR: NVIDIA_API_KEY not set")
        return

    print("NIM API Burst Test")
    print("=" * 50)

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

    print("Testing deepseek-v4-flash with increasing burst sizes...")

    for burst_size in [5, 10, 15, 20, 30, 40, 50]:
        print(f"\n--- Burst size: {burst_size} ---")
        success = 0
        errors_503 = 0
        errors_other = 0

        start = time.time()
        for i in range(burst_size):
            try:
                client.generate(user_prompt=f"Test {i}", temperature=0.1)
                success += 1
            except Exception as e:
                if "503" in str(e):
                    errors_503 += 1
                else:
                    errors_other += 1
                # Don't print every error, just count
            # Small delay to see if rate limiter helps
            if i < burst_size - 1:
                time.sleep(0.1)

        elapsed = time.time() - start
        print(f"  Success: {success}/{burst_size} ({success/burst_size*100:.1f}%)")
        print(f"  503 errors: {errors_503}, Other: {errors_other}")
        print(f"  Time: {elapsed:.1f}s, Rate: {success/elapsed*60:.1f} RPM")

        if errors_503 > 0:
            print(f"  >>> 503 threshold reached at burst size {burst_size}")

        # Cool down between burst tests
        time.sleep(2)


if __name__ == "__main__":
    burst_test()
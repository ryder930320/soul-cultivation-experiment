#!/usr/bin/env python3
"""
Very quick NIM API burst test
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter


def main():
    api_key = os.getenv("NVIDIA_API_KEY")
    if not api_key:
        print("ERROR: NVIDIA_API_KEY not set")
        return

    config = NIMModelConfig(
        model_id="deepseek-ai/deepseek-v4-flash",
        temperature=0.7,
        max_tokens=30,
        rpm_limit=120,
        rpm_buffer=0.8,
        timeout_sec=15,  # shorter timeout
    )
    limiter = RateLimiter(config.rpm_limit, config.rpm_buffer)
    client = NIMClient(config, limiter, system_prompt="You are a helpful assistant.")

    print("Quick burst test")
    print("=" * 40)

    for burst in [5, 10, 15, 20]:
        print(f"\nBurst {burst}: ", end="", flush=True)
        success = 0
        errors_503 = 0

        for i in range(burst):
            try:
                client.generate(user_prompt=f"T{i}", temperature=0.1)
                success += 1
            except Exception as e:
                if "503" in str(e):
                    print("503!", end=" ", flush=True)
                else:
                    pass
            # No delay - pure burst

        print(f" {success}/{burst} OK ({success/burst*100:.0f}%)")

        if success < burst:
            print(">>> 503 detected!")
            break

        time.sleep(1)


if __name__ == "__main__":
    main()
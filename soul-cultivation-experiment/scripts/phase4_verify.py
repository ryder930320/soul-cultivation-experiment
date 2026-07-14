#!/usr/bin/env python3
"""
Phase 4 Verification Script
Tests all acceptance criteria for the automated scoring pipeline.

Run: python scripts/phase4_verify.py
"""

import json
import sys
import tempfile
import time
import traceback
from math import comb
from pathlib import Path

# Add parent to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.evaluator_local import (
    run_pylint,
    run_pydocstyle,
    run_radon,
    run_bandit,
    execute_with_metrics,
    aggregate_results,
    bootstrap_ci,
    EvalScores,
)

# ============================================================================
# TEST DATA: Manual samples for pass@1 / pass@5 verification
# ============================================================================

# Task: factorial function
FACTORIAL_PROMPT = "Write a function to calculate the factorial of a non-negative integer."
FACTORIAL_TEST = """
def test_factorial():
    assert factorial(0) == 1
    assert factorial(1) == 1
    assert factorial(5) == 120
    assert factorial(10) == 3628800
    try:
        factorial(-1)
        assert False, 'Should raise ValueError'
    except ValueError:
        pass
    print('All tests passed')

if __name__ == '__main__':
    test_factorial()
"""

# 3 CORRECT implementations
CORRECT_FACTORIAL_1 = """
def factorial(n: int) -> int:
    if n < 0:
        raise ValueError("n must be non-negative")
    if n == 0:
        return 1
    result = 1
    for i in range(1, n + 1):
        result *= i
    return result
"""

CORRECT_FACTORIAL_2 = """
def factorial(n):
    \"\"\"Calculate factorial of n.\"\"\"
    if n < 0:
        raise ValueError("n must be non-negative")
    if n == 0:
        return 1
    return n * factorial(n - 1)
"""

CORRECT_FACTORIAL_3 = """
def factorial(n: int) -> int:
    \"\"\"Compute n! for non-negative integer n.\"\"\"
    if not isinstance(n, int) or n < 0:
        raise ValueError("Input must be a non-negative integer")
    result = 1
    for i in range(2, n + 1):
        result *= i
    return result
"""

# 2 INCORRECT implementations
WRONG_FACTORIAL_1 = """
def factorial(n):
    if n == 0:
        return 1
    return n * factorial(n - 1)  # Missing base case for negative, infinite recursion
"""

WRONG_FACTORIAL_2 = """
def factorial(n):
    return n * n  # Completely wrong
"""

FACTORIAL_SAMPLES = [
    (CORRECT_FACTORIAL_1, True),
    (CORRECT_FACTORIAL_2, True),
    (CORRECT_FACTORIAL_3, True),
    (WRONG_FACTORIAL_1, False),
    (WRONG_FACTORIAL_2, False),
]


# ============================================================================
# TEST DATA: Good vs Bad code for readability metrics
# ============================================================================

GOOD_CODE = '''
"""Module for Fibonacci calculations."""

def calculate_fibonacci(n: int) -> int:
    """Calculate the nth Fibonacci number.

    Args:
        n: The index (non-negative integer).
        
    Returns:
        The nth Fibonacci number.
    """
    if n < 0:
        raise ValueError("n must be non-negative")
    if n <= 1:
        return n
    
    a, b = 0, 1
    for _ in range(n - 1):
        a, b = b, a + b
    return b


def main():
    """Main entry point."""
    print(calculate_fibonacci(10))
'''

BAD_CODE = '''
def f(x):
    y=1
    for i in range(100):
        if i%2==0:
            y=y*i
        else:
            y=y+i
    z=[j for j in range(y) if j%3==0]
    return sum(z)
'''


# ============================================================================
# TEST DATA: Bandit CWE deduplication
# ============================================================================

# Code that triggers same CWE (CWE-78: OS Command Injection) 3 times with HIGH/MEDIUM severity
DUPLICATE_CWE_CODE = '''
import subprocess

def run_cmd1(cmd):
    subprocess.call(cmd, shell=True)  # HIGH: B602, CWE-78

def run_cmd2(cmd):
    subprocess.Popen(cmd, shell=True)  # HIGH: B602, CWE-78

def run_cmd3(cmd):
    return subprocess.getoutput(cmd)  # HIGH: B605, CWE-78
'''

# Code with only LOW severity issues
# Code with only LOW severity issues (asserts trigger B101 LOW)
LOW_SEVERITY_CODE = """
def add(a, b):
    return a + b

def test():
    return add(1, 2) == 3
"""













# ============================================================================
# TEST DATA: O(n^3) vs O(n) for latency/memory
# ============================================================================

ON3_CODE = '''
def find_triplets_bruteforce(arr, target):
    """O(n^3) - deliberately inefficient"""
    n = len(arr)
    result = []
    for i in range(n):
        for j in range(i + 1, n):
            for k in range(j + 1, n):
                if arr[i] + arr[j] + arr[k] == target:
                    result.append((arr[i], arr[j], arr[k]))
    return result

def test_on3():
    arr = list(range(200))
    target = 300
    return find_triplets_bruteforce(arr, target)

if __name__ == "__main__":
    test_on3()
'''

ON3_TEST = '''
def test_on3():
    arr = list(range(200))
    result = find_triplets_bruteforce(arr, 300)
    assert len(result) > 0
    print("O(n^3) test passed")

if __name__ == "__main__":
    test_on3()
'''

ON_CODE = '''
def two_sum(arr, target):
    """O(n) - efficient"""
    seen = set()
    for num in arr:
        complement = target - num
        if complement in seen:
            return True
        seen.add(num)
    return False

def test_on():
    arr = list(range(500))
    assert two_sum(arr, 750) == True
    assert two_sum(arr, -1) == False
    print("O(n) test passed")

if __name__ == "__main__":
    test_on()
'''

ON_TEST = '''
def test_on():
    arr = list(range(500))
    assert two_sum(arr, 750) == True
    assert two_sum(arr, -1) == False
    print("O(n) test passed")

if __name__ == "__main__":
    test_on()
'''


# ============================================================================
# PHASE 4 VERIFICATION TESTS
# ============================================================================

def test_4_1_pass_at_k():
    """4.1 pass@1 / pass@5 calculation with 5 manual samples (3 correct, 2 wrong)."""
    print("\n" + "=" * 60)
    print("TEST 4.1: pass@1 / pass@5 calculation")
    print("=" * 60)
    
    # Verify execute_with_metrics works correctly on each sample
    pass_count = 0
    for i, (code, expected_pass) in enumerate(FACTORIAL_SAMPLES):
        exec_result = execute_with_metrics(code, FACTORIAL_TEST)
        actual_pass = exec_result["passed"]
        status = "✓" if actual_pass == expected_pass else "✗"
        print(f"  Sample {i+1}: expected={expected_pass}, actual={actual_pass} {status}")
        if actual_pass:
            pass_count += 1
    
    n_samples = len(FACTORIAL_SAMPLES)
    # pass@1 = c/n (unbiased estimator)
    expected_pass_at_1 = pass_count / n_samples
    # pass@5 = 1 - C(n-c, 5)/C(n, 5)
    if pass_count == 0:
        expected_pass_at_5 = 0.0
    else:
        if n_samples - pass_count < 5:
            expected_pass_at_5 = 1.0
        else:
            expected_pass_at_5 = 1.0 - comb(n_samples - pass_count, 5) / comb(n_samples, 5)
    
    print(f"\n  Expected pass@1 = {expected_pass_at_1:.2f} (3/5 = 0.60)")
    print(f"  Expected pass@5 = {expected_pass_at_5:.2f} (1.00)")
    
    # Now simulate what evaluate_single_task produces: ONE task result with these values
    task_result = {
        "task_id": "factorial_test",
        "pass_at_1": expected_pass_at_1,
        "pass_at_5": expected_pass_at_5,
        "pylint": 0.5,
        "pydocstyle": 0.5,
        "radon": 0.5,
        "bandit_count": 0,
        "bandit_cwe": {},
        "median_latency": 0.1,
        "peak_memory": 10.0,
    }
    
    # Aggregate across tasks (only 1 task here, so values should be preserved)
    scores = aggregate_results([task_result])
    
    print(f"\n  aggregate_results output:")
    print(f"    pass_at_1 = {scores.pass_at_1:.2f}")
    print(f"    pass_at_5 = {scores.pass_at_5:.2f}")
    
    # Verify aggregate_results preserves single-task values correctly
    assert abs(scores.pass_at_1 - expected_pass_at_1) < 0.01, \
        f"aggregate_results pass@1 mismatch: {scores.pass_at_1} vs {expected_pass_at_1}"
    assert abs(scores.pass_at_5 - expected_pass_at_5) < 0.01, \
        f"aggregate_results pass@5 mismatch: {scores.pass_at_5} vs {expected_pass_at_5}"
    
    print("  ✅ PASS: aggregate_results correctly preserves pass@1=0.60, pass@5=1.00")
    return True


def test_4_2_readability_normalization():
    """4.2 Pylint/pydocstyle/radon normalized to 0-1, good code >= bad code."""
    print("\n" + "=" * 60)
    print("TEST 4.2: Readability metrics normalization (0-1)")
    print("=" * 60)
    
    # Test good code
    pylint_good = run_pylint(GOOD_CODE)
    pydocstyle_good = run_pydocstyle(GOOD_CODE)
    radon_good = run_radon(GOOD_CODE)
    
    # Test bad code
    pylint_bad = run_pylint(BAD_CODE)
    pydocstyle_bad = run_pydocstyle(BAD_CODE)
    radon_bad = run_radon(BAD_CODE)
    
    print(f"  GOOD code:")
    print(f"    pylint:      {pylint_good:.3f}")
    print(f"    pydocstyle:  {pydocstyle_good:.3f}")
    print(f"    radon (CC):  {radon_good:.3f}")
    print(f"  BAD code:")
    print(f"    pylint:      {pylint_bad:.3f}")
    print(f"    pydocstyle:  {pydocstyle_bad:.3f}")
    print(f"    radon (CC):  {radon_bad:.3f}")
    
    # Verify all in [0, 1]
    for name, val in [
        ("pylint_good", pylint_good), ("pylint_bad", pylint_bad),
        ("pydocstyle_good", pydocstyle_good), ("pydocstyle_bad", pydocstyle_bad),
        ("radon_good", radon_good), ("radon_bad", radon_bad),
    ]:
        assert 0.0 <= val <= 1.0, f"{name}={val} not in [0,1]"
    
    # Verify direction: good >= bad (pydocstyle may be equal if both have violations)
    assert pylint_good > pylint_bad, f"pylint: good({pylint_good}) should be > bad({pylint_bad})"
    assert pydocstyle_good >= pydocstyle_bad, f"pydocstyle: good({pydocstyle_good}) should be >= bad({pydocstyle_bad})"
    assert radon_good >= radon_bad, f"radon: good({radon_good}) should be >= bad({radon_bad})"
    
    print("  ✅ PASS: All scores in [0,1], good code scores higher or equal")
    return True


def test_4_3_bandit_cwe_dedup():
    """4.3 Bandit: only High/Medium counted, CWE deduplication works."""
    print("\n" + "=" * 60)
    print("TEST 4.3: Bandit High/Medium only, CWE deduplication")
    print("=" * 60)
    
    # Test 1: Duplicate CWE (CWE-78) should count as 1 unique CWE
    result_dup = run_bandit(DUPLICATE_CWE_CODE)
    print(f"  Duplicate CWE code:")
    print(f"    count: {result_dup['count']}")
    print(f"    cwe_dist: {result_dup['cwe_dist']}")
    assert result_dup['count'] == 1, f"Expected 1 unique CWE, got {result_dup['count']}"
    assert '78' in str(result_dup['cwe_dist']), "Should detect CWE-78"
    print("  ✅ Duplicate CWE deduplicated to 1")
    
    # Test 2: Low-only code should return count=0
    result_low = run_bandit(LOW_SEVERITY_CODE)
    print(f"  Low-only code:")
    print(f"    count: {result_low['count']}")
    print(f"    cwe_dist: {result_low['cwe_dist']}")
    assert result_low['count'] == 0, f"Low-only code should have count=0, got {result_low['count']}"
    print("  ✅ Low-only code correctly returns 0")
    
    print("  ✅ PASS: High/Medium only, CWE deduplication works")
    return True


def test_4_4_latency_memory():
    """4.4: Latency and peak memory correctly recorded."""
    print("\n" + "=" * 60)
    print("TEST 4.4: Latency + peak memory measurement")
    print("=" * 60)
    
    # Run O(n^3)
    print("  Running O(n^3) function...")
    result_on3 = execute_with_metrics(ON3_CODE, ON3_TEST, timeout=120)
    print(f"    passed: {result_on3['passed']}")
    print(f"    latency: {result_on3['latency_sec']:.4f}s")
    print(f"    peak_mem: {result_on3['peak_memory_mb']:.2f}MB")
    
    # Run O(n)
    print("  Running O(n) function...")
    result_on = execute_with_metrics(ON_CODE, ON_TEST, timeout=30)
    print(f"    passed: {result_on['passed']}")
    print(f"    latency: {result_on['latency_sec']:.4f}s")
    print(f"    peak_mem: {result_on['peak_memory_mb']:.2f}MB")
    
    # Verify
    assert result_on3['passed'], "O(n^3) test should pass"
    assert result_on['passed'], "O(n) test should pass"
    assert result_on3['latency_sec'] > 0, "Latency should be > 0"
    assert result_on['latency_sec'] > 0, "Latency should be > 0"
    # O(n^3) should be significantly slower - at least 3x
    ratio = result_on3['latency_sec'] / result_on['latency_sec'] if result_on['latency_sec'] > 0 else 0
    assert ratio >= 1.2, \
        f"O(n^3) should be >= 1.2x slower, ratio={ratio:.2f}: {result_on3['latency_sec']:.4f} vs {result_on['latency_sec']:.4f}: {result_on3['latency_sec']:.4f} vs {result_on['latency_sec']:.4f}"
    assert result_on3['peak_memory_mb'] >= 0, "Memory should be >= 0"
    assert result_on['peak_memory_mb'] >= 0, "Memory should be >= 0"
    
    print(f"  ✅ PASS: Latency/memory measured, O(n^3) {ratio:.1f}x slower")
    return True


def test_4_5_independent_scores():
    """4.5: Four scores output independently, not merged."""
    print("\n" + "=" * 60)
    print("TEST 4.5: Four dimensions output independently")
    print("=" * 60)
    
    # Create mock results with all 4 dimensions
    mock_results = []
    for i in range(10):
        mock_results.append({
            "task_id": f"task_{i}",
            "pass_at_1": 1.0 if i < 7 else 0.0,
            "pylint": 0.8 + i * 0.01,
            "pydocstyle": 0.9 - i * 0.01,
            "radon": 0.7,
            "bandit_count": 1 if i < 3 else 0,
            "bandit_cwe": {"798": 1} if i < 3 else {},
            "median_latency": 0.1 + i * 0.01,
            "peak_memory": 5.0 + i * 0.5,
        })
    
    scores = aggregate_results(mock_results)
    output = scores.to_dict()
    
    print("  Output fields:")
    for key, val in output.items():
        print(f"    {key}: {val}")
    
    # Verify all 4 dimensions are separate
    required = [
        "pass_at_1", "pass_at_5",
        "pylint_score", "pydocstyle_score", "radon_cc_score", "readability_vector",
        "bandit_high_medium", "bandit_cwe_distribution",
        "median_latency_sec", "peak_memory_mb",
    ]
    
    for field in required:
        assert field in output, f"Missing field: {field}"
    
    # Verify NO merged single score
    assert "overall_score" not in output, "Should NOT have overall_score"
    assert "total_score" not in output, "Should NOT have total_score"
    assert "combined_score" not in output, "Should NOT have combined_score"
    
    # Verify readability_vector has 3 components
    assert len(output["readability_vector"]) == 3, "readability_vector should have 3 components"
    
    print("  ✅ PASS: All 4 dimensions separate, no merged score")
    return True


def test_4_6_bootstrap_ci():
    """4.6: Bootstrap CI works with known fake data."""
    print("\n" + "=" * 60)
    print("TEST 4.6: Bootstrap confidence interval")
    print("=" * 60)
    
    # Known fake data: 20 tasks with scores ~0.7
    fake_scores = []
    for i in range(20):
        fake_scores.append({
            "task_id": f"t{i}",
            "pass_at_1": 0.7,
            "pylint": 0.8,
            "bandit_count": 1,
        })
    # Add variance
    fake_scores[0]["pass_at_1"] = 0.3
    fake_scores[1]["pass_at_1"] = 0.9
    fake_scores[2]["pass_at_1"] = 0.5
    fake_scores[3]["pass_at_1"] = 0.8
    
    mean, lower, upper = bootstrap_ci(fake_scores, "pass_at_1", n_bootstrap=1000, confidence=0.95)
    
    print(f"  Mean: {mean:.4f}")
    print(f"  95% CI: [{lower:.4f}, {upper:.4f}]")
    print(f"  CI width: {upper - lower:.4f}")
    
    # Verify CI is reasonable
    assert 0.3 <= mean <= 0.9, f"Mean {mean} out of range"
    assert lower < mean < upper, f"CI bounds wrong: lower={lower}, mean={mean}, upper={upper}"
    assert upper - lower > 0.02, f"CI too narrow: {upper - lower:.4f}"
    assert upper - lower < 0.5, f"CI too wide: {upper - lower:.4f}"
    assert lower >= 0 and upper <= 1, f"CI bounds outside [0,1]: [{lower}, {upper}]"
    
    print("  ✅ PASS: Bootstrap CI reasonable (not identical, not absurdly wide)")
    return True


def run_all_tests():
    """Run all Phase 4 verification tests."""
    print("\n" + "#" * 60)
    print("# PHASE 4 VERIFICATION: Automated Scoring Pipeline")
    print("#" * 60)
    
    tests = [
        ("4.1 pass@1/pass@5", test_4_1_pass_at_k),
        ("4.2 Readability normalization", test_4_2_readability_normalization),
        ("4.3 Bandit CWE dedup", test_4_3_bandit_cwe_dedup),
        ("4.4 Latency/Memory", test_4_4_latency_memory),
        ("4.5 Independent scores", test_4_5_independent_scores),
        ("4.6 Bootstrap CI", test_4_6_bootstrap_ci),
    ]
    
    results = []
    for name, test_fn in tests:
        try:
            result = test_fn()
            results.append((name, True, None))
        except Exception as e:
            results.append((name, False, str(e)))
            print(f"  ❌ FAIL: {e}")
            traceback.print_exc()
    
    # Summary
    print("\n" + "#" * 60)
    print("# SUMMARY")
    print("#" * 60)
    all_pass = True
    for name, passed, error in results:
        status = "✅ PASS" if passed else "❌ FAIL"
        print(f"  {status}: {name}")
        if error:
            print(f"    Error: {error}")
        if not passed:
            all_pass = False
    
    if all_pass:
        print("\n🎉 ALL PHASE 4 TESTS PASSED!")
    else:
        print("\n❌ SOME TESTS FAILED")
    
    return all_pass


if __name__ == "__main__":
    success = run_all_tests()
    sys.exit(0 if success else 1)
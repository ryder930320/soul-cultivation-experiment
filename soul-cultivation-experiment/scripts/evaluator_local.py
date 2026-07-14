#!/usr/bin/env python3
"""
Local Evaluator - runs code evaluation without Docker.
Uses subprocess with timeout and resource limits for safety.
"""

import json
import logging
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class EvalScores:
    """Aggregated evaluation scores for a prompt version."""
    # Correctness
    pass_at_1: float = 0.0
    pass_at_5: float = 0.0

    # Readability (normalized 0-1)
    pylint_score: float = 0.0
    pydocstyle_score: float = 0.0
    radon_cc_score: float = 0.0
    readability_vector: List[float] = field(default_factory=list)

    # Security
    bandit_high_medium: int = 0
    bandit_cwe_distribution: Dict[str, int] = field(default_factory=dict)

    # Efficiency
    median_latency_sec: float = 0.0
    peak_memory_mb: float = 0.0

    # Metadata
    n_tasks: int = 0
    n_samples_per_task: int = 0
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pass_at_1": self.pass_at_1,
            "pass_at_5": self.pass_at_5,
            "pylint_score": self.pylint_score,
            "pydocstyle_score": self.pydocstyle_score,
            "radon_cc_score": self.radon_cc_score,
            "readability_vector": self.readability_vector,
            "bandit_high_medium": self.bandit_high_medium,
            "bandit_cwe_distribution": self.bandit_cwe_distribution,
            "median_latency_sec": self.median_latency_sec,
            "peak_memory_mb": self.peak_memory_mb,
            "n_tasks": self.n_tasks,
            "n_samples_per_task": self.n_samples_per_task,
            "errors": self.errors,
        }

    @classmethod
    def empty(cls) -> "EvalScores":
        return cls()


def run_pylint(code: str) -> float:
    """Run pylint, return normalized score 0-1."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
        f.write(code)
        tmp_path = f.name

    try:
        result = subprocess.run(
            ["pylint", "--output-format=json", tmp_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        Path(tmp_path).unlink(missing_ok=True)

        if result.returncode not in (0, 1, 2, 4, 8, 16, 32):
            return 0.0

        issues = json.loads(result.stdout) if result.stdout else []
        error_count = sum(1 for i in issues if i["type"] in ("error", "fatal"))
        warning_count = sum(1 for i in issues if i["type"] == "warning")
        convention_count = sum(1 for i in issues if i["type"] in ("convention", "refactor"))

        penalty = error_count * 0.3 + warning_count * 0.1 + convention_count * 0.02
        return max(0.0, 1.0 - penalty)
    except Exception:
        Path(tmp_path).unlink(missing_ok=True)
        return 0.0


def run_pydocstyle(code: str) -> float:
    """Check docstring coverage/style, return 0-1."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
        f.write(code)
        tmp_path = f.name

    try:
        result = subprocess.run(
            ["pydocstyle", tmp_path],
            capture_output=True,
            text=True,
            timeout=20,
        )
        Path(tmp_path).unlink(missing_ok=True)

        if result.returncode == 0:
            return 1.0
        violations = len(result.stdout.strip().split("\n")) if result.stdout.strip() else 0
        return max(0.0, 1.0 - violations * 0.05)
    except Exception:
        Path(tmp_path).unlink(missing_ok=True)
        return 0.0


def run_radon(code: str) -> float:
    """Cyclomatic complexity via radon, return inverted normalized score."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
        f.write(code)
        tmp_path = f.name

    try:
        result = subprocess.run(
            ["radon", "cc", "-j", tmp_path],
            capture_output=True,
            text=True,
            timeout=20,
        )
        Path(tmp_path).unlink(missing_ok=True)

        if result.returncode != 0 or not result.stdout.strip():
            return 0.5

        data = json.loads(result.stdout)
        complexities = []
        for file_data in data.values():
            for item in file_data:
                if item["type"] in ("function", "method"):
                    complexities.append(item["complexity"])

        if not complexities:
            return 0.5

        avg_cc = np.mean(complexities)
        if avg_cc <= 5:
            return 1.0
        elif avg_cc <= 10:
            return 0.5
        else:
            return 0.0
    except Exception:
        Path(tmp_path).unlink(missing_ok=True)
        return 0.0


def run_bandit(code: str) -> Dict:
    """Run Bandit, return count and CWE distribution (HIGH+MEDIUM only)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
        f.write(code)
        tmp_path = f.name

    try:
        result = subprocess.run(
            ["bandit", "-f", "json", "-r", tmp_path, "-ll"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        Path(tmp_path).unlink(missing_ok=True)

        if result.returncode not in (0, 1):
            return {"count": 0, "cwe_dist": {}}

        data = json.loads(result.stdout) if result.stdout else {"results": []}
        high_med = [r for r in data.get("results", [])
                    if r["issue_severity"] in ("HIGH", "MEDIUM")]

        cwe_seen = set()
        cwe_dist = {}
        for issue in high_med:
            cwe = issue.get("issue_cwe", {}).get("id", "UNKNOWN")
            if cwe not in cwe_seen:
                cwe_seen.add(cwe)
                cwe_dist[cwe] = cwe_dist.get(cwe, 0) + 1

        return {"count": len(cwe_seen), "cwe_dist": cwe_dist}
    except Exception:
        Path(tmp_path).unlink(missing_ok=True)
        return {"count": 0, "cwe_dist": {}}


# =============================================================================
# PAIRED INTERLEAVED PERFORMANCE MEASUREMENT - Built programmatically to avoid format issues
# =============================================================================

def _build_perf_template(user_code: str, test_code: str) -> str:
    """Build the performance measurement script with proper escaping."""
    lines = []
    lines.append("import sys")
    lines.append("import time")
    lines.append("import tracemalloc")
    lines.append("import ast")
    lines.append("import inspect")
    lines.append("import re")
    lines.append("")
    lines.append("# ===== USER CODE =====")
    lines.append(user_code)
    lines.append("")
    lines.append("# ===== TEST CODE =====")
    lines.append(test_code)
    lines.append("")
    lines.append("# ===== STEP 1: Correctness check =====")
    lines.append("test_funcs = [obj for name, obj in globals().items() ")
    lines.append("              if name.startswith('test_') and callable(obj)]")
    lines.append("")
    lines.append("if not test_funcs:")
    lines.append("    print('__CORRECTNESS__:ERROR:No test function found', file=sys.stderr)")
    lines.append("    sys.exit(1)")
    lines.append("")
    lines.append("test_func = test_funcs[0]")
    lines.append("")
    lines.append("try:")
    lines.append("    test_func()")
    lines.append("    print('__CORRECTNESS__:PASS')")
    lines.append("except Exception as e:")
    lines.append("    print('__CORRECTNESS__:FAIL: ' + str(e), file=sys.stderr)")
    lines.append("    traceback.print_exc()")
    lines.append("    sys.exit(1)")
    lines.append("")
    lines.append("# ===== STEP 2: Performance measurement with PAIRED INTERLEAVED baseline subtraction =====")
    lines.append("test_source = inspect.getsource(test_func)")
    lines.append("")
    lines.append("target_func_name = None")
    lines.append("sample_inputs = []")
    lines.append("")
    lines.append("# ---- A) AST-based extraction of target function and static arguments ----")
    lines.append("try:")
    lines.append("    tree = ast.parse(test_source)")
    lines.append("    for node in ast.walk(tree):")
    lines.append("        # Case A: return find_triplets(arr, target)")
    lines.append("        if isinstance(node, ast.Return) and isinstance(node.value, ast.Call):")
    lines.append("            if isinstance(node.value.func, ast.Name):")
    lines.append("                target_func_name = node.value.func.id")
    lines.append("                args = []")
    lines.append("                valid = True")
    lines.append("                for arg in node.value.args:")
    lines.append("                    if isinstance(arg, ast.Constant):")
    lines.append("                        args.append(arg.value)")
    lines.append("                    elif isinstance(arg, ast.UnaryOp) and isinstance(arg.op, ast.USub) and isinstance(arg.operand, ast.Constant):")
    lines.append("                        args.append(-arg.operand.value)")
    lines.append("                    elif isinstance(arg, ast.Call):")
    lines.append("                        if (isinstance(arg.func, ast.Name) and arg.func.id == 'list' and")
    lines.append("                            arg.args and isinstance(arg.args[0], ast.Call) and")
    lines.append("                            isinstance(arg.args[0].func, ast.Name) and")
    lines.append("                            arg.args[0].func.id == 'range'):")
    lines.append("                            if arg.args[0].args and isinstance(arg.args[0].args[0], ast.Constant):")
    lines.append("                                args.append(list(range(arg.args[0].args[0].value)))")
    lines.append("                        else:")
    lines.append("                            valid = False")
    lines.append("                            break")
    lines.append("                    elif isinstance(arg, ast.Name):")
    lines.append("                        valid = False")
    lines.append("                        break")
    lines.append("                    else:")
    lines.append("                        valid = False")
    lines.append("                        break")
    lines.append("                if valid and args:")
    lines.append("                    sample_inputs.append(tuple(args))")
    lines.append("        # Case B: assert target_func(arr, target) == True")
    lines.append("        elif isinstance(node, ast.Assert):")
    lines.append("            if isinstance(node.test, ast.Compare):")
    lines.append("                left = node.test.left")
    lines.append("                if isinstance(left, ast.Call):")
    lines.append("                    if isinstance(left.func, ast.Name):")
    lines.append("                        target_func_name = left.func.id")
    lines.append("                        args = []")
    lines.append("                        valid = True")
    lines.append("                        for arg in left.args:")
    lines.append("                            if isinstance(arg, ast.Constant):")
    lines.append("                                args.append(arg.value)")
    lines.append("                            elif isinstance(arg, ast.UnaryOp) and isinstance(arg.op, ast.USub) and isinstance(arg.operand, ast.Constant):")
    lines.append("                                args.append(-arg.operand.value)")
    lines.append("                            elif isinstance(arg, ast.Call):")
    lines.append("                                if (isinstance(arg.func, ast.Name) and arg.func.id == 'list' and")
    lines.append("                                    arg.args and isinstance(arg.args[0], ast.Call) and")
    lines.append("                                    isinstance(arg.args[0].func, ast.Name) and")
    lines.append("                                    arg.args[0].func.id == 'range'):")
    lines.append("                                    if arg.args[0].args and isinstance(arg.args[0].args[0], ast.Constant):")
    lines.append("                                        args.append(list(range(arg.args[0].args[0].value)))")
    lines.append("                            elif isinstance(arg, ast.Name):")
    lines.append("                                valid = False")
    lines.append("                                break")
    lines.append("                            else:")
    lines.append("                                valid = False")
    lines.append("                                break")
    lines.append("                        if valid and args:")
    lines.append("                            sample_inputs.append(tuple(args))")
    lines.append("except Exception:")
    lines.append("    pass")
    lines.append("")
    lines.append("# ---- B) Fallback patterns ----")
    lines.append("if not target_func_name or not sample_inputs:")
    lines.append("    # Detect by function name in test source")
    lines.append("    if 'find_triplets_bruteforce' in test_source or 'find_triplets' in test_source:")
    lines.append("        target_func_name = 'find_triplets_bruteforce'")
    lines.append("        sample_inputs = [(list(range(100)), 150)]")
    lines.append("    elif 'two_sum' in test_source:")
    lines.append("        target_func_name = 'two_sum'")
    lines.append("        sample_inputs = [(list(range(100)), 150)]")
    lines.append("    else:")
    lines.append("        call_match = re.search(r'(\\w+)\\s*\\(', test_source)")
    lines.append("        if call_match:")
    lines.append("            target_func_name = call_match.group(1)")
    lines.append("        sample_inputs = [()]")
    lines.append("")
    lines.append("# ---- C) Runtime capture of concrete inputs by monkey-patching ----")
    lines.append("if target_func_name:")
    lines.append("    original_target = globals().get(target_func_name)")
    lines.append("    captured_inputs = []")
    lines.append("")
    lines.append("    def capture_wrapper(*args, **kwargs):")
    lines.append("        captured_inputs.append((args, kwargs))")
    lines.append("        return original_target(*args, **kwargs)")
    lines.append("")
    lines.append("    globals()[target_func_name] = capture_wrapper")
    lines.append("")
    lines.append("    try:")
    lines.append("        test_func()")
    lines.append("    except Exception:")
    lines.append("        pass")
    lines.append("")
    lines.append("    globals()[target_func_name] = original_target")
    lines.append("")
    lines.append("    if captured_inputs:")
    lines.append("        sample_inputs = [args for args, _ in captured_inputs]")
    lines.append("")
    lines.append("# Final fallback")
    lines.append("if not sample_inputs:")
    lines.append("    sample_inputs = [()]")
    lines.append("")
    lines.append('print("Target func: " + str(target_func_name), file=sys.stderr)')
    lines.append('print("Sample inputs: " + str(sample_inputs), file=sys.stderr)')
    lines.append("")
    lines.append("target_func = globals().get(target_func_name)")
    lines.append("if target_func is None or not callable(target_func):")
    lines.append("    print('__PERF__:ERROR:Target function not found', file=sys.stderr)")
    lines.append("    sys.exit(1)")
    lines.append("")
    lines.append("# ===== PAIRED INTERLEAVED MEASUREMENT =====")
    lines.append("def _time_call(fn, *args):")
    lines.append('    """Time a single call, return (elapsed_sec, peak_mb)."""')
    lines.append("    tracemalloc.start()")
    lines.append("    t0 = time.perf_counter()")
    lines.append("    try:")
    lines.append("        fn(*args)")
    lines.append("    except Exception as e:")
    lines.append("        print('__PERF__:ERROR: ' + str(e), file=sys.stderr)")
    lines.append("    elapsed = time.perf_counter() - t0")
    lines.append("    _, peak = tracemalloc.get_traced_memory()")
    lines.append("    tracemalloc.stop()")
    lines.append("    return elapsed, peak / 1024 / 1024")
    lines.append("")
    lines.append("# Warm-up: run both baseline and target a few times to stabilize")
    lines.append("for args in sample_inputs:")
    lines.append("    for _ in range(3):")
    lines.append("        _time_call(lambda: None, ())")
    lines.append("        _time_call(target_func, *args)")
    lines.append("")
    lines.append("# Paired interleaved measurement: each round = baseline then target, take difference")
    lines.append("diffs = []")
    lines.append("peak_mems = []")
    lines.append("")
    lines.append("for _ in range(10):")
    lines.append("    # 1. Measure baseline (empty function)")
    lines.append("    t_baseline, _ = _time_call(lambda: None, ())")
    lines.append("    ")
    lines.append("    # 2. Immediately measure target (same system state)")
    lines.append("    t_target, peak_mb = _time_call(target_func, *sample_inputs[0])")
    lines.append("    ")
    lines.append("    # 3. Paired difference for this round")
    lines.append("    diffs.append(max(0.0, t_target - t_baseline))")
    lines.append("    peak_mems.append(peak_mb)")
    lines.append("")
    lines.append("# Result: median of paired differences")
    lines.append("diffs.sort()")
    lines.append("median_net_latency = diffs[len(diffs) // 2]")
    lines.append("max_peak_memory = max(peak_mems)")
    lines.append("")
    lines.append('print("__PERF__:" + str(median_net_latency) + ":" + str(max_peak_memory))')
    return "\n".join(lines)


def execute_with_metrics(code: str, test_code: str, timeout: int = 30) -> Dict:
    """
    Execute generated code with unit tests in isolated process.
    Returns: {"passed": bool, "latency_sec": float, "peak_memory_mb": float, "stdout": str, "stderr": str}
    
    Two-step process:
    1. Correctness: run test function once (pass/fail)
    2. Performance: directly time the target function with extracted inputs (no pytest overhead)
       using PAIRED INTERLEAVED baseline subtraction (baseline & target in same round)
    """
    perf_code = _build_perf_template(code, test_code)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
        f.write(perf_code)
        tmp_path = f.name

    try:
        result = subprocess.run(
            ["python", tmp_path],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        stdout = result.stdout or ""
        stderr = result.stderr or ""

        # Parse correctness
        passed = "__CORRECTNESS__:PASS" in stdout

        # Parse performance (net latency after paired baseline subtraction)
        latency = 0.0
        peak_mem = 0.0
        for line in stdout.split("\n"):
            if line.startswith("__PERF__:"):
                parts = line.split(":")
                if len(parts) == 3:
                    latency = float(parts[1])
                    peak_mem = float(parts[2])
                break

        Path(tmp_path).unlink(missing_ok=True)
        return {
            "passed": passed,
            "latency_sec": latency,
            "peak_memory_mb": peak_mem,
            "stdout": stdout,
            "stderr": stderr,
        }
    except subprocess.TimeoutExpired:
        Path(tmp_path).unlink(missing_ok=True)
        return {
            "passed": False,
            "latency_sec": timeout,
            "peak_memory_mb": 0.0,
            "stdout": "",
            "stderr": "TIMEOUT",
        }
    except Exception as e:
        Path(tmp_path).unlink(missing_ok=True)
        return {
            "passed": False,
            "latency_sec": 0.0,
            "peak_memory_mb": 0.0,
            "stdout": "",
            "stderr": str(e),
        }


def evaluate_single_task(
    prompt: str,
    task: Dict,
    codegen_client: Any,
    n_samples: int = 5,
    temperature: float = 0.7,
) -> Dict:
    """Generate n_samples for one task, run all evaluations."""
    task_id = task.get("task_id", "unknown")
    test_code = task.get("test", task.get("test_code", ""))

    if not test_code:
        return {"task_id": task_id, "error": "no test code"}

    # Create a new codegen client with the prompt as system_prompt
    from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter
    codegen_client = NIMClient(
        model_config=NIMModelConfig(
            model_id=codegen_client.model_config.model_id,
            temperature=temperature,
            max_tokens=codegen_client.model_config.max_tokens,
            rpm_limit=codegen_client.model_config.rpm_limit,
            rpm_buffer=codegen_client.model_config.rpm_buffer,
            timeout_sec=codegen_client.model_config.timeout_sec,
            extra_body=codegen_client.model_config.extra_body,
        ),
        rate_limiter=codegen_client.rate_limiter,
        system_prompt=prompt,
    )

    codes = []
    for i in range(n_samples):
        code = codegen_client.generate(
            user_prompt=task["prompt"],
            temperature=temperature,
        )
        codes.append(code)
        if i < n_samples - 1:
            time.sleep(2.0)  # Delay between samples within a task

    # Evaluate each sample
    pass_count = 0
    pylint_scores = []
    pydocstyle_scores = []
    radon_scores = []
    bandit_counts = []
    all_cwe = {}
    latencies = []
    memories = []

    for code in codes:
        # Correctness + performance
        exec_result = execute_with_metrics(code, test_code)
        if exec_result["passed"]:
            pass_count += 1
        latencies.append(exec_result["latency_sec"])
        memories.append(exec_result["peak_memory_mb"])

        # Style & security
        pylint_scores.append(run_pylint(code))
        pydocstyle_scores.append(run_pydocstyle(code))
        radon_scores.append(run_radon(code))
        bandit = run_bandit(code)
        bandit_counts.append(bandit["count"])
        for cwe, cnt in bandit["cwe_dist"].items():
            all_cwe[cwe] = all_cwe.get(cwe, 0) + cnt

    # pass@1 = c/n (unbiased estimator)
    # pass@5 = 1 - C(n-c, 5)/C(n, 5) = prob at least 1 of 5 passes
    n_samples = len(codes)
    pass_at_1 = pass_count / n_samples if n_samples > 0 else 0.0
    if pass_count == 0:
        pass_at_5 = 0.0
    else:
        # 1 - C(n-c, 5) / C(n, 5)
        from math import comb
        if n_samples >= 5:
            pass_at_5 = 1.0 - comb(n_samples - pass_count, 5) / comb(n_samples, 5)
        else:
            pass_at_5 = 1.0 if pass_count > 0 else 0.0

    return {
        "task_id": task_id,
        "pass_at_1": pass_at_1,
        "pass_at_5": pass_at_5,
        "pylint": np.mean(pylint_scores) if pylint_scores else 0,
        "pydocstyle": np.mean(pydocstyle_scores) if pydocstyle_scores else 0,
        "radon": np.mean(radon_scores) if radon_scores else 0,
        "bandit_count": sum(bandit_counts),
        "bandit_cwe": all_cwe,
        "median_latency": np.median(latencies) if latencies else 0,
        "peak_memory": max(memories) if memories else 0,
    }


def evaluate_prompt(
    prompt: str,
    test_cases: List[Dict],
    codegen_client: Any,
    n_samples: int = 1,  # Reduced to 1 to avoid 503
    temperature: float = 0.7,
    max_workers: int = 1,
) -> EvalScores:
    """
    Full evaluation of a prompt on a set of test cases.
    Returns aggregated EvalScores.
    """
    logger.info("Evaluating prompt on {len} tasks, {n} samples each (sequential)".format(
        len=len(test_cases), n=n_samples))

    task_results = []

    # Sequential execution with delay between tasks
    for i, task in enumerate(test_cases):
        try:
            result = evaluate_single_task(prompt, task, codegen_client, n_samples, temperature)
            task_results.append(result)
            logger.debug("Task {id} done ({i}/{total})".format(
                id=task.get('task_id', 'unknown'), i=i+1, total=len(test_cases)))
            if i < len(test_cases) - 1:
                time.sleep(1.5)  # Delay between tasks to avoid 503
        except Exception as e:
            logger.error("Task {id} failed: {e}".format(
                id=task.get('task_id', 'unknown'), e=e))
            task_results.append({"task_id": task.get("task_id", "unknown"), "error": str(e)})

    return aggregate_results(task_results)


def aggregate_results(all_results: List[Dict]) -> EvalScores:
    """Aggregate per-task results into overall EvalScores."""
    scores = EvalScores()
    valid = [r for r in all_results if "error" not in r]
    if not valid:
        return scores

    n_tasks = len(valid)
    scores.n_tasks = n_tasks
    scores.n_samples_per_task = 5  # assumed

    # pass@1 and pass@5 - average the per-task pass@k values
    pass1_values = [r.get("pass_at_1", 0.0) for r in valid]
    pass5_values = [r.get("pass_at_5", 0.0) for r in valid]
    scores.pass_at_1 = float(np.mean(pass1_values))
    scores.pass_at_5 = float(np.mean(pass5_values))

    # Readability vector
    pylint_avg = np.mean([r["pylint"] for r in valid])
    pydocstyle_avg = np.mean([r["pydocstyle"] for r in valid])
    radon_avg = np.mean([r["radon"] for r in valid])
    scores.pylint_score = pylint_avg
    scores.pydocstyle_score = pydocstyle_avg
    scores.radon_cc_score = radon_avg
    scores.readability_vector = [pylint_avg, pydocstyle_avg, radon_avg]

    # Security
    total_bandit = sum(r["bandit_count"] for r in valid)
    merged_cwe = {}
    for r in valid:
        for cwe, cnt in r["bandit_cwe"].items():
            merged_cwe[cwe] = merged_cwe.get(cwe, 0) + cnt
    scores.bandit_high_medium = int(np.mean([r["bandit_count"] for r in valid])) if valid else 0
    scores.bandit_cwe_distribution = merged_cwe

    # Efficiency
    latencies = [r["median_latency"] for r in valid]
    memories = [r["peak_memory"] for r in valid]
    scores.median_latency_sec = np.median(latencies) if latencies else 0
    scores.peak_memory_mb = np.median(memories) if memories else 0

    return scores


def bootstrap_ci(scores_list: List[Dict], metric: str, n_bootstrap: int = 1000, confidence: float = 0.95) -> tuple:
    """Bootstrap confidence interval for a metric across tasks."""
    values = [r.get(metric, 0) for r in scores_list if "error" not in r]
    if len(values) < 2:
        return (np.mean(values) if values else 0, 0, 0)

    boots = []
    for _ in range(n_bootstrap):
        sample = np.random.choice(values, size=len(values), replace=True)
        boots.append(np.mean(sample))

    boots.sort()
    alpha = (1 - confidence) / 2
    lower = boots[int(alpha * n_bootstrap)]
    upper = boots[int((1 - alpha) * n_bootstrap)]
    return (np.mean(values), lower, upper)


# For backward compatibility
from pathlib import Path
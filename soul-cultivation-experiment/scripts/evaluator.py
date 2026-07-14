"""
Automated Evaluation Suite

Runs completely automated, zero-LLM-judgement evaluation:
- pass@k (correctness via unit tests)
- Pylint + pydocstyle + radon (readability/maintainability)
- Bandit (security, High+Medium only, CWE-deduped)
- Efficiency (latency, peak memory)

All tools run inside Docker sandbox for safety.
"""

import json
import logging
import subprocess
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import docker
import numpy as np

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter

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
    radon_cc_score: float = 0.0  # cyclomatic complexity (inverted: lower is better)
    readability_vector: List[float] = field(default_factory=list)  # [pylint, pydocstyle, radon]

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


class DockerSandbox:
    """
    Manages a Docker container for safe code execution.
    Reuses a single container per evaluation run.
    """

    def __init__(self, image: str = "soul-cultivation-sandbox", timeout: int = 30):
        self.image = image
        self.timeout = timeout
        self.client = docker.from_env()
        self.container = None

    def __enter__(self):
        self.container = self.client.containers.run(
            self.image,
            command="sleep infinity",
            detach=True,
            mem_limit="512m",
            cpu_period=100000,
            cpu_quota=50000,  # 0.5 CPU
            network_mode="none",  # No network access
            remove=True,
        )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.container:
            try:
                self.container.stop(timeout=2)
            except Exception:
                pass

    def run_code(self, code: str, test_code: str) -> Dict[str, Any]:
        """
        Run user code + test code in sandbox.
        Returns: {"passed": bool, "stdout": str, "stderr": str, "latency_sec": float, "peak_memory_mb": float}
        """
        # Write code to temp file in container
        full_code = f"""
import sys
import tracemalloc
import time

# User code
{code}

# Test code
{test_code}

# Execute with measurement
tracemalloc.start()
start = time.perf_counter()
try:
    # Tests will run via pytest or direct calls
    pass
except Exception as e:
    print(f"TEST_ERROR: {{e}}", file=sys.stderr)
finally:
    current, peak = tracemalloc.get_traced_memory()
    elapsed = time.perf_counter() - start
    tracemalloc.stop()
    print(f"__METRICS__:{elapsed:.6f}:{peak / 1024 / 1024:.2f}")
"""

        # Write to container
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(full_code)
            local_path = f.name

        try:
            # Copy to container
            container_path = "/tmp/test_run.py"
            with open(local_path, "rb") as f:
                data = f.read()
            self.container.put_archive("/tmp", self._make_tar("test_run.py", data))

            # Run
            start = time.perf_counter()
            exec_result = self.container.exec_run(
                f"python {container_path}",
                timeout=self.timeout,
                demux=True,
            )
            elapsed = time.perf_counter() - start

            stdout = exec_result.output[0].decode("utf-8", errors="replace") if exec_result.output[0] else ""
            stderr = exec_result.output[1].decode("utf-8", errors="replace") if exec_result.output[1] else ""

            # Parse metrics
            latency = elapsed
            peak_mem = 0.0
            for line in stdout.split("\n"):
                if line.startswith("__METRICS__:"):
                    _, lat_str, mem_str = line.split(":")
                    latency = float(lat_str)
                    peak_mem = float(mem_str)
                    break

            # Check if tests passed
            passed = exec_result.exit_code == 0 and "FAILED" not in stdout and "ERROR" not in stdout

            return {
                "passed": passed,
                "stdout": stdout,
                "stderr": stderr,
                "latency_sec": latency,
                "peak_memory_mb": peak_mem,
                "exit_code": exec_result.exit_code,
            }
        finally:
            Path(local_path).unlink(missing_ok=True)

    def run_linter(self, code: str, tool: str) -> Dict[str, Any]:
        """Run pylint, pydocstyle, radon, or bandit on code."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            local_path = f.name

        try:
            container_path = "/tmp/lint_target.py"
            with open(local_path, "rb") as f:
                data = f.read()
            self.container.put_archive("/tmp", self._make_tar("lint_target.py", data))

            cmd_map = {
                "pylint": f"pylint --output-format=json {container_path}",
                "pydocstyle": f"pydocstyle --count {container_path}",
                "radon": f"radon cc {container_path} -j",
                "bandit": f"bandit -r {container_path} -f json -ll",  # -ll = only HIGH+MEDIUM
            }

            if tool not in cmd_map:
                raise ValueError(f"Unknown tool: {tool}")

            result = self.container.exec_run(cmd_map[tool], timeout=60)
            stdout = result.output[0].decode("utf-8", errors="replace") if result.output[0] else ""
            stderr = result.output[1].decode("utf-8", errors="replace") if result.output[1] else ""

            return {
                "exit_code": result.exit_code,
                "stdout": stdout,
                "stderr": stderr,
            }
        finally:
            Path(local_path).unlink(missing_ok=True)

    def _make_tar(self, filename: str, data: bytes) -> bytes:
        import tarfile
        import io
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo(name=filename)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()


def build_sandbox_image(dockerfile_path: Path = Path("../Dockerfile")) -> str:
    """Build the sandbox Docker image."""
    client = docker.from_env()
    image, _ = client.images.build(
        path=str(dockerfile_path.parent),
        dockerfile=dockerfile_path.name,
        tag="soul-cultivation-sandbox",
        rm=True,
    )
    return image.tags[0]


def evaluate_single_sample(
    prompt: str,
    task: Dict,
    codegen_client: NIMClient,
    sandbox: DockerSandbox,
    n_samples: int = 5,
) -> List[Dict]:
    """
    Generate n_samples for one task, run tests and linters on each.
    Returns list of result dicts per sample.
    """
    results = []
    test_code = task.get("test", task.get("test_code", ""))

    for _ in range(n_samples):
        # Generate code
        code = codegen_client.generate(
            system_prompt=prompt,
            user_prompt=task["prompt"],
            temperature=0.7,
        )

        # Run tests
        test_result = sandbox.run_code(code, test_code)

        # Run linters (only if tests pass to save time, or always)
        lint_results = {}
        for tool in ["pylint", "pydocstyle", "radon", "bandit"]:
            try:
                lint_results[tool] = sandbox.run_linter(code, tool)
            except Exception as e:
                logger.warning(f"{tool} failed: {e}")
                lint_results[tool] = {"error": str(e)}

        results.append({
            "task_id": task["task_id"],
            "code": code,
            "test_result": test_result,
            "lint_results": lint_results,
        })

    return results


def parse_pylint_output(output: str) -> float:
    """Parse pylint JSON output, return normalized score 0-1."""
    try:
        data = json.loads(output)
        if not data:
            return 0.0
        # Pylint score is in messages, or global evaluation
        # Simplified: use global note if available
        for msg in data:
            if msg.get("type") == "score":
                raw = msg.get("message", "0/10")
                try:
                    return float(raw.split("/")[0]) / 10.0
                except Exception:
                    pass
        return 0.5  # default mid
    except Exception:
        return 0.5


def parse_pydocstyle_output(output: str) -> float:
    """Parse pydocstyle --count output, return 1.0 if no violations else 0.0."""
    try:
        # Output is just a number (count of violations)
        count = int(output.strip().split("\n")[0]) if output.strip() else 0
        return 1.0 if count == 0 else max(0.0, 1.0 - count * 0.1)
    except Exception:
        return 0.5


def parse_radon_output(output: str) -> float:
    """Parse radon JSON output, return normalized cyclomatic complexity score."""
    try:
        data = json.loads(output)
        if not data:
            return 1.0
        # Average CC across all functions
        ccs = []
        for file_data in data.values():
            for item in file_data:
                if item["type"] in ("function", "method"):
                    ccs.append(item["complexity"])
        if not ccs:
            return 1.0
        avg_cc = np.mean(ccs)
        # Normalize: CC 1-5 = good (1.0), 6-10 = medium (0.5), >10 = bad (0.0)
        if avg_cc <= 5:
            return 1.0
        elif avg_cc <= 10:
            return 0.5
        else:
            return 0.0
    except Exception:
        return 0.5


def parse_bandit_output(output: str) -> Dict[str, Any]:
    """Parse bandit JSON, return count and CWE distribution (HIGH+MEDIUM only)."""
    try:
        data = json.loads(output)
        results = data.get("results", [])
        cwe_counts = {}
        for r in results:
            severity = r.get("issue_severity", "").upper()
            if severity not in ("HIGH", "MEDIUM"):
                continue
            cwe = r.get("issue_cwe", {}).get("id", "UNKNOWN")
            cwe_counts[cwe] = cwe_counts.get(cwe, 0) + 1
        return {
            "count": len([r for r in results if r.get("issue_severity", "").upper() in ("HIGH", "MEDIUM")]),
            "cwe_distribution": cwe_counts,
        }
    except Exception:
        return {"count": 0, "cwe_distribution": {}}


def aggregate_results(all_results: List[List[Dict]]) -> EvalScores:
    """
    def aggregate_results(all_results: List[List[Dict]]) -> EvalScores:
        """Aggregate per-task, per-sample results into overall EvalScores."""
        scores = EvalScores()

        # Flatten
        all_samples = [s for task_results in all_results for s in task_results]
        if not all_samples:
            return scores

        n_tasks = len(all_results)
        n_samples = len(all_results[0]) if all_results else 0
        scores.n_tasks = n_tasks
        scores.n_samples_per_task = n_samples

        # pass@1 and pass@5 - use per-task values
        tasks_passed = {task_results[0]["task_id"]: [] for task_results in all_results}
        for task_results in all_results:
            task_id = task_results[0]["task_id"]
            for s in task_results:
                passed = s["test_result"]["passed"]
                tasks_passed[task_id].append(passed)

        # pass@1 = mean of per-task c/n (unbiased estimator)
        # pass@5 = mean of per-task (1 - C(n-c,5)/C(n,5))
        pass1_values = []
        pass5_values = []
        for task_id, passes in tasks_passed.items():
            c = sum(passes)
            n = len(passes)
            pass1 = c / n if n > 0 else 0.0
            if c == 0:
                pass5 = 0.0
            else:
                from math import comb
                if n >= 5:
                    pass5 = 1.0 - comb(n - c, 5) / comb(n, 5)
                else:
                    pass5 = 1.0
            pass1_values.append(pass1)
            pass5_values.append(pass5)
        scores.pass_at_1 = float(np.mean(pass1_values)) if pass1_values else 0.0
        scores.pass_at_5 = float(np.mean(pass5_values)) if pass5_values else 0.0

    # Readability: average across all samples
    pylint_scores = []
    pydocstyle_scores = []
    radon_scores = []
    latencies = []
    peak_mems = []

    for task_results in all_results:
        for s in task_results:
            lr = s["lint_results"]

            # Pylint
            pylint_out = lr.get("pylint", {}).get("stdout", "")
            pylint_scores.append(parse_pylint_output(pylint_out))

            # pydocstyle
            pydoc_out = lr.get("pydocstyle", {}).get("stdout", "")
            pydocstyle_scores.append(parse_pydocstyle_output(pydoc_out))

            # radon
            radon_out = lr.get("radon", {}).get("stdout", "")
            radon_scores.append(parse_radon_output(radon_out))

            # Efficiency
            latencies.append(s["test_result"]["latency_sec"])
            peak_mems.append(s["test_result"]["peak_memory_mb"])

    scores.pylint_score = float(np.mean(pylint_scores)) if pylint_scores else 0.0
    scores.pydocstyle_score = float(np.mean(pydocstyle_scores)) if pydocstyle_scores else 0.0
    scores.radon_cc_score = float(np.mean(radon_scores)) if radon_scores else 0.0
    scores.readability_vector = [
        scores.pylint_score,
        scores.pydocstyle_score,
        scores.radon_cc_score,
    ]

    # Security: aggregate across all samples, dedupe by CWE per task
    all_cwes = {}
    bandit_counts = []
    for task_results in all_results:
        task_cwes = set()
        for s in task_results:
            br = s["lint_results"].get("bandit", {})
            count = br.get("count", 0) if isinstance(br, dict) else 0
            cwe_dist = br.get("cwe_distribution", {}) if isinstance(br, dict) else {}
            bandit_counts.append(count)
            for cwe in cwe_dist:
                task_cwes.add(cwe)
        for cwe in task_cwes:
            all_cwes[cwe] = all_cwes.get(cwe, 0) + 1

    scores.bandit_high_medium = int(np.mean(bandit_counts)) if bandit_counts else 0
    scores.bandit_cwe_distribution = all_cwes

    # Efficiency
    scores.median_latency_sec = float(np.median(latencies)) if latencies else 0.0
    scores.peak_memory_mb = float(np.median(peak_mems)) if peak_mems else 0.0

    return scores


def evaluate_prompt(
    prompt: str,
    test_cases: List[Dict],
    codegen_client: NIMClient,
    n_samples: int = 5,
    sandbox_image: str = "soul-cultivation-sandbox",
    parallel_tasks: int = 4,
) -> EvalScores:
    """
    Main entry point: evaluate a prompt on a set of test cases.
    Returns aggregated EvalScores.
    """
    logger.info(f"Evaluating prompt on {len(test_cases)} tasks, {n_samples} samples each")

    # Build sandbox image if needed
    try:
        client = docker.from_env()
        client.images.get(sandbox_image)
    except docker.errors.ImageNotFound:
        logger.info("Building sandbox image...")
        build_sandbox_image()

    with DockerSandbox(image=sandbox_image) as sandbox:
        # Parallel task execution
        all_results = []
        with ThreadPoolExecutor(max_workers=parallel_tasks) as ex:
            futures = {
                ex.submit(
                    evaluate_single_sample,
                    prompt, task, codegen_client, sandbox, n_samples
                ): task["task_id"]
                for task in test_cases
            }
            for fut in as_completed(futures):
                task_id = futures[fut]
                try:
                    result = fut.result()
                    all_results.append(result)
                    logger.debug(f"Task {task_id} done")
                except Exception as e:
                    logger.error(f"Task {task_id} failed: {e}")
                    all_results.append([])

    return aggregate_results(all_results)


def bootstrap_ci(scores: EvalScores, test_cases: List[Dict], n_bootstrap: int = 1000) -> Dict[str, tuple]:
    """
    Compute bootstrap confidence intervals for key metrics.
    Since we don't have raw per-task data here, this is a placeholder.
    Real implementation would resample the per-task results.
    """
    # Placeholder - would need to store per-task results
    return {
        "pass_at_1": (scores.pass_at_1, scores.pass_at_1),
        "pass_at_5": (scores.pass_at_5, scores.pass_at_5),
        "pylint_score": (scores.pylint_score, scores.pylint_score),
        "bandit_high_medium": (scores.bandit_high_medium, scores.bandit_high_medium),
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--prompt-file", type=Path, required=True)
    parser.add_argument("--test-file", type=Path, required=True)
    parser.add_argument("--n-samples", type=int, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    prompt = args.prompt_file.read_text()
    test_cases = [json.loads(line) for line in args.test_file.read_text().splitlines()]

    config = NIMModelConfig(
        model_id="deepseek-ai/deepseek-v4-flash",
        temperature=0.7,
        max_tokens=16384,
        rpm_limit=120,
        rpm_buffer=0.8,
        extra_body={"chat_template_kwargs": {"thinking": True, "reasoning_effort": "high"}},
    )
    limiter = RateLimiter(config.rpm_limit, config.rpm_buffer)
    client = NIMClient(config, limiter)

    scores = evaluate_prompt(prompt, test_cases, client, n_samples=args.n_samples)

    args.output.write_text(json.dumps(scores.to_dict(), ensure_ascii=False, indent=2))
    print(f"Results saved to {args.output}")
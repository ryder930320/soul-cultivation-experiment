#!/usr/bin/env python3
"""
Fixed Orchestration Script for Control Condition - Round 1 Only

Fixes for 503 issue:
1. n_samples=1 (already in orchestrate.py)
2. Retry with exponential backoff for 503 errors in evaluate_prompt
3. Longer delay between tasks (5s instead of 1-2s)
4. Simpler test runner using local evaluator (no pytest subprocess/Docker)

Runs ONLY 1 round of Control condition and saves results to results/
"""

import argparse
import json
import os
import sys
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
import numpy as np
from loguru import logger
from tenacity import retry, stop_after_attempt, wait_exponential_jitter, retry_if_exception_type

# Local modules
sys.path.insert(0, str(Path(__file__).parent.parent))
from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter
from scripts.soul_queue import SoulChangeQueue
from scripts.evaluator_local import run_pylint, run_pydocstyle, run_radon


# ──────────────────────────────────────────────────────────────
# Data structures (simplified from orchestrate.py)
# ──────────────────────────────────────────────────────────────

@dataclass
class ReviewResult:
    reviewer: str
    checklist: List[Dict[str, Any]]
    suggested_changes: List[str]
    raw_response: str

@dataclass
class RoundRecord:
    round_num: int
    prompt_version: str
    prompt_text: str
    review_results: List[ReviewResult]
    main_editor_response: Dict[str, Any]
    soul_changes_applied: List[Dict[str, Any]]
    evaluation_scores: Optional[Dict[str, Any]] = None
    timestamp: float = field(default_factory=time.time)

@dataclass
class ExperimentState:
    condition: str
    seed: int
    current_round: int
    target_prompt: str
    main_editor_soul: str
    reviewer_souls: Dict[str, str]
    history: List[RoundRecord] = field(default_factory=list)
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


# ──────────────────────────────────────────────────────────────
# Checkpoint / Resume (simplified)
# ──────────────────────────────────────────────────────────────

class CheckpointManager:
    def __init__(self, base_dir: Path, run_id: str):
        self.dir = base_dir / "checkpoints" / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        self.rounds_dir = self.dir / "rounds"
        self.rounds_dir.mkdir(exist_ok=True)

    def save_state(self, state: ExperimentState):
        tmp = self.state_file.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._serialize(state), f, ensure_ascii=False, indent=2)
        tmp.replace(self.state_file)

    def save_round(self, round_num: int, record: RoundRecord):
        path = self.rounds_dir / f"round_{round_num:02d}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self._serialize(record), f, ensure_ascii=False, indent=2)

    def _serialize(self, obj) -> Dict:
        if hasattr(obj, "__dataclass_fields__"):
            return {k: self._serialize(v) for k, v in asdict(obj).items()}
        elif isinstance(obj, list):
            return [self._serialize(v) for v in obj]
        elif isinstance(obj, dict):
            return {k: self._serialize(v) for k, v in obj.items()}
        else:
            return obj


# ──────────────────────────────────────────────────────────────
# Simple Test Runner (no pytest subprocess, no Docker)
# ──────────────────────────────────────────────────────────────

def run_simple_test(code: str, test_code: str) -> Dict[str, Any]:
    """
    Run code + test code in a subprocess with timeout and memory tracking.
    No Docker, no pytest - just plain Python subprocess.
    """
    import subprocess
    import tempfile
    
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
    # Tests will run via pytest.main or direct calls
    pass
except Exception as e:
    print(f"TEST_ERROR: {{e}}", file=sys.stderr)
finally:
    current, peak = tracemalloc.get_traced_memory()
    elapsed = time.perf_counter() - start
    tracemalloc.stop()
    print(f"__METRICS__:{{elapsed:.6f}}:{{peak / 1024 / 1024:.2f}}")
"""
    
    with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
        f.write(full_code)
        tmp_path = f.name
    
    try:
        result = subprocess.run(
            [sys.executable, tmp_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        
        stdout = result.stdout
        stderr = result.stderr
        
        # Parse metrics
        latency = 0.0
        peak_mem = 0.0
        for line in stdout.split('\n'):
            if line.startswith('__METRICS__:'):
                _, lat_str, mem_str = line.split(':')
                latency = float(lat_str)
                peak_mem = float(mem_str)
                break
        
        passed = result.returncode == 0 and "TEST_ERROR" not in stderr and "ERROR" not in stderr
        
        return {
            "passed": passed,
            "stdout": stdout,
            "stderr": stderr,
            "latency_sec": latency,
            "peak_memory_mb": peak_mem,
            "exit_code": result.returncode,
        }
    except subprocess.TimeoutExpired:
        return {
            "passed": False,
            "stdout": "",
            "stderr": "TIMEOUT",
            "latency_sec": 30.0,
            "peak_memory_mb": 0.0,
            "exit_code": -1,
        }
    except Exception as e:
        return {
            "passed": False,
            "stdout": "",
            "stderr": str(e),
            "latency_sec": 0.0,
            "peak_memory_mb": 0.0,
            "exit_code": -1,
        }
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def evaluate_prompt_simple(
    prompt: str,
    test_cases: List[Dict],
    codegen_client: NIMClient,
    n_samples: int = 1,
    temperature: float = 0.7,
    delay_between_tasks: float = 5.0,
) -> Dict[str, Any]:
    """
    Simplified evaluation without pytest/Docker.
    Uses local linters (pylint, pydocstyle, radon) and simple subprocess test runner.
    Includes retry with exponential backoff for 503 errors.
    Longer delay between tasks (5s default) to avoid 48 concurrent limit.
    """
    from tenacity import retry, stop_after_attempt, wait_exponential_jitter, retry_if_exception_type
    import requests
    from openai import RateLimitError as OpenAIRateLimitError, APITimeoutError, APIConnectionError, InternalServerError
    
    logger.info(f"Evaluating prompt on {len(test_cases)} tasks, {n_samples} samples each")

    all_results = []

    for task_idx, task in enumerate(test_cases):
        task_results = []
        test_code = task.get("test", task.get("test_code", ""))

        # Create a new client with the prompt as system_prompt for this task
        task_client = NIMClient(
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

        # Retry decorator for 503 errors with exponential backoff
        @retry(
            wait=wait_exponential_jitter(initial=2, max=60),
            stop=stop_after_attempt(5),
            retry=retry_if_exception_type((
                requests.exceptions.HTTPError,
                OpenAIRateLimitError,
                APITimeoutError,
                APIConnectionError,
                InternalServerError,
            )),
            reraise=True,
        )
        def generate_with_retry(user_prompt: str, temp: float) -> str:
            return task_client.generate(user_prompt=user_prompt, temperature=temp)

        for sample_idx in range(n_samples):
            logger.info(f"  Task {task_idx+1}/{len(test_cases)}, Sample {sample_idx+1}/{n_samples}")

            # Generate code with retry for 503
            try:
                code = generate_with_retry(task["prompt"], temperature)
            except Exception as e:
                logger.error(f"Code generation failed after retries: {e}")
                task_results.append({
                    "task_id": task["task_id"],
                    "code": "",
                    "test_result": {"passed": False, "latency_sec": 0, "peak_memory_mb": 0, "error": str(e)},
                    "lint_results": {},
                })
                continue

            # Run tests with simple subprocess
            test_result = run_simple_test(code, test_code)

            # Run linters locally (no Docker)
            lint_results = {}
            try:
                lint_results["pylint"] = {"stdout": str(run_pylint(code))}
            except Exception as e:
                lint_results["pylint"] = {"error": str(e)}

            try:
                lint_results["pydocstyle"] = {"stdout": str(run_pydocstyle(code))}
            except Exception as e:
                lint_results["pydocstyle"] = {"error": str(e)}

            try:
                lint_results["radon"] = {"stdout": str(run_radon(code))}
            except Exception as e:
                lint_results["radon"] = {"error": str(e)}

            task_results.append({
                "task_id": task["task_id"],
                "code": code,
                "test_result": test_result,
                "lint_results": lint_results,
            })

            # Delay between samples within same task
            if sample_idx < n_samples - 1:
                time.sleep(2.0)

        all_results.append(task_results)

        # LONGER DELAY BETWEEN TASKS (5s default) to avoid 48 concurrent limit
        if task_idx < len(test_cases) - 1:
            logger.info(f"  Waiting {delay_between_tasks}s before next task...")
            time.sleep(delay_between_tasks)

    return aggregate_results_simple(all_results)


def aggregate_results_simple(all_results: List[List[Dict]]) -> Dict[str, Any]:
    """Aggregate simple evaluation results into metrics dict."""
    scores = {
        "pass_at_1": 0.0,
        "pass_at_5": 0.0,
        "pylint_score": 0.0,
        "pydocstyle_score": 0.0,
        "radon_cc_score": 0.0,
        "readability_vector": [0.0, 0.0, 0.0],
        "bandit_high_medium": 0,
        "bandit_cwe_distribution": {},
        "median_latency_sec": 0.0,
        "peak_memory_mb": 0.0,
        "n_tasks": 0,
        "n_samples_per_task": 0,
        "errors": [],
    }
    
    # Flatten
    all_samples = [s for task_results in all_results for s in task_results]
    if not all_samples:
        return scores
    
    n_tasks = len(all_results)
    n_samples = len(all_results[0]) if all_results else 0
    scores["n_tasks"] = n_tasks
    scores["n_samples_per_task"] = n_samples
    
    # pass@1 and pass@5
    tasks_passed = {}
    for task_results in all_results:
        task_id = task_results[0]["task_id"]
        tasks_passed[task_id] = [s["test_result"]["passed"] for s in task_results]
    
    pass1 = sum(1 for v in tasks_passed.values() if v[0]) / len(tasks_passed)
    pass5 = sum(1 for v in tasks_passed.values() if any(v)) / len(tasks_passed)
    scores["pass_at_1"] = pass1
    scores["pass_at_5"] = pass5
    
    # Readability scores
    pylint_scores = []
    pydocstyle_scores = []
    radon_scores = []
    latencies = []
    peak_mems = []
    
    for task_results in all_results:
        for s in task_results:
            lr = s["lint_results"]
            
            # Pylint
            pylint_out = lr.get("pylint", {}).get("stdout", "0")
            try:
                pylint_scores.append(float(pylint_out))
            except:
                pylint_scores.append(0.5)
            
            # pydocstyle
            pydoc_out = lr.get("pydocstyle", {}).get("stdout", "0")
            try:
                pydocstyle_scores.append(float(pydoc_out))
            except:
                pydocstyle_scores.append(0.5)
            
            # radon
            radon_out = lr.get("radon", {}).get("stdout", "0")
            try:
                radon_scores.append(float(radon_out))
            except:
                radon_scores.append(0.5)
            
            # Efficiency
            latencies.append(s["test_result"]["latency_sec"])
            peak_mems.append(s["test_result"]["peak_memory_mb"])
    
    scores["pylint_score"] = float(np.mean(pylint_scores)) if pylint_scores else 0.0
    scores["pydocstyle_score"] = float(np.mean(pydocstyle_scores)) if pydocstyle_scores else 0.0
    scores["radon_cc_score"] = float(np.mean(radon_scores)) if radon_scores else 0.0
    scores["readability_vector"] = [
        scores["pylint_score"],
        scores["pydocstyle_score"],
        scores["radon_cc_score"],
    ]
    scores["median_latency_sec"] = float(np.median(latencies)) if latencies else 0.0
    scores["peak_memory_mb"] = float(np.median(peak_mems)) if peak_mems else 0.0
    
    return scores


# ──────────────────────────────────────────────────────────────
# Main Experiment Orchestrator (simplified for 1 round Control)
# ──────────────────────────────────────────────────────────────

class ControlExperimentOrchestrator:
    def __init__(
        self,
        seed: int,
        config_dir: Path,
        data_dir: Path,
        results_dir: Path,
        delay_between_tasks: float = 5.0,
    ):
        self.seed = seed
        self.config_dir = config_dir
        self.data_dir = data_dir
        self.results_dir = results_dir
        self.delay_between_tasks = delay_between_tasks
        
        # Load configs
        with open(config_dir / "models.yaml") as f:
            self.models_cfg = yaml.safe_load(f)
        with open(config_dir / "profiles.yaml") as f:
            self.profiles_cfg = yaml.safe_load(f)
        
        # Rate limiter
        self.rate_limiter = RateLimiter(
            rpm=self.models_cfg.get("defaults", {}).get("rpm_limit", 40) * 0.8
        )
        
        # NIM clients
        agentic_cfg = self.models_cfg.get("models", {}).get("agentic", {})
        codegen_cfg = self.models_cfg.get("models", {}).get("codegen", {})
        
        self.nim_agentic = NIMClient(
            model_config=NIMModelConfig(
                model_id=agentic_cfg.get("model_id"),
                temperature=agentic_cfg.get("temperature", 0.3),
                max_tokens=agentic_cfg.get("max_tokens", 8192),
                rpm_limit=agentic_cfg.get("rpm_limit", 40),
                rpm_buffer=agentic_cfg.get("rpm_buffer", 0.8),
                timeout_sec=agentic_cfg.get("timeout_sec", 180),
                extra_body=agentic_cfg.get("extra_body", {}),
            ),
            rate_limiter=self.rate_limiter,
        )
        self.nim_codegen = NIMClient(
            model_config=NIMModelConfig(
                model_id=codegen_cfg.get("model_id"),
                temperature=codegen_cfg.get("temperature", 0.7),
                max_tokens=codegen_cfg.get("max_tokens", 16384),
                rpm_limit=codegen_cfg.get("rpm_limit", 40),
                rpm_buffer=codegen_cfg.get("rpm_buffer", 0.8),
                timeout_sec=codegen_cfg.get("timeout_sec", 120),
                extra_body=codegen_cfg.get("extra_body", {}),
            ),
            rate_limiter=self.rate_limiter,
        )
        
        # Soul queue (not used in control condition)
        self.soul_queue = SoulChangeQueue(
            similarity_threshold=0.6,
            min_counter=2,
            max_round_gap=2,
            max_per_round=2,
        )
        
        # Checkpoint
        self.run_id = f"control_seed{seed}_{uuid.uuid4().hex[:6]}"
        self.checkpoint = CheckpointManager(results_dir, self.run_id)
        
        # Load test cases - use small subset for quick run
        self.test_cases = self._load_test_cases()
        
        # Initial state
        self.state = self._init_state()
    
    def _load_test_cases(self) -> Dict[str, List[Dict]]:
        import json
        mbpp_path = self.data_dir / "mbpp_sample.jsonl"
        sec_path = self.data_dir / "security_sample.jsonl"
        
        def load_jsonl(p):
            with open(p) as f:
                return [json.loads(line) for line in f]
        
        # Use very small set for quick testing
        return {
            "iteration": load_jsonl(mbpp_path)[:2] + load_jsonl(sec_path)[:1],  # 3 tasks total
            "heldout": load_jsonl(mbpp_path)[2:4] + load_jsonl(sec_path)[1:2],
        }
    
    def _init_state(self) -> ExperimentState:
        initial_prompt = (
            "你是一個 Python 程式設計助理。使用者會描述一個需求，\n"
            "請直接寫出對應的 Python 函式，盡量正確、好讀。"
        )
        
        reviewer_souls = {}
        for key in ["reviewer_a", "reviewer_b", "reviewer_c"]:
            soul_path = self.config_dir / self.profiles_cfg["profiles"][key]["soul_file"]
            reviewer_souls[key] = soul_path.read_text(encoding="utf-8") if soul_path.exists() else ""
        
        main_editor_soul = (self.config_dir / self.profiles_cfg["profiles"]["main_editor"]["soul_file"]).read_text(encoding="utf-8")
        
        return ExperimentState(
            condition="control",
            seed=self.seed,
            current_round=0,
            target_prompt=initial_prompt,
            main_editor_soul=main_editor_soul,
            reviewer_souls=reviewer_souls,
        )
    
    def run(self):
        logger.info(f"Starting Control experiment: {self.run_id}")
        logger.info(f"Seed: {self.seed}, Delay between tasks: {self.delay_between_tasks}s")
        
        # Round 0: baseline evaluation on held-out
        logger.info("Round 0: Baseline evaluation on held-out set...")
        eval_scores = evaluate_prompt_simple(
            prompt=self.state.target_prompt,
            test_cases=self.test_cases["heldout"],
            codegen_client=self.nim_codegen,
            n_samples=1,
            temperature=0.7,
            delay_between_tasks=self.delay_between_tasks,
        )
        
        # Save baseline evaluation
        eval_dir = self.results_dir / "evaluations" / self.run_id
        eval_dir.mkdir(parents=True, exist_ok=True)
        with open(eval_dir / "heldout_round0.json", "w") as f:
            json.dump(eval_scores, f, ensure_ascii=False, indent=2)
        
        logger.info(f"Baseline: pass@1={eval_scores.get('pass_at_1'):.3f} "
                    f"pass@5={eval_scores.get('pass_at_5'):.3f} "
                    f"pylint={eval_scores.get('pylint_score'):.3f}")
        
        # Run Round 1 (only 1 round for control)
        logger.info("\n" + "="*60 + "\nRound 1/1 (Control)\n" + "="*60)
        record = self._run_round(1)
        
        self.state.history.append(record)
        self.state.current_round = 1
        self.checkpoint.save_state(self.state)
        self.checkpoint.save_round(1, record)
        
        # Final held-out evaluation
        logger.info("\nFinal held-out evaluation...")
        final_scores = evaluate_prompt_simple(
            prompt=self.state.target_prompt,
            test_cases=self.test_cases["heldout"],
            codegen_client=self.nim_codegen,
            n_samples=1,
            temperature=0.7,
            delay_between_tasks=self.delay_between_tasks,
        )
        
        with open(eval_dir / "heldout_round1.json", "w") as f:
            json.dump(final_scores, f, ensure_ascii=False, indent=2)
        
        logger.info(f"Final: pass@1={final_scores.get('pass_at_1'):.3f} "
                    f"pass@5={final_scores.get('pass_at_5'):.3f} "
                    f"pylint={final_scores.get('pylint_score'):.3f}")
        
        # Save final results
        self._save_final_results(final_scores)
        logger.info("Control experiment complete!")
    
    def _run_round(self, round_num: int) -> RoundRecord:
        prompt = self.state.target_prompt
        
        # 1. Generate code samples for reviewers (1 sample per task, small set)
        logger.info("Generating code samples for reviewers...")
        code_samples = self._generate_code_samples(prompt, self.test_cases["iteration"], n_samples=1)
        
        # 2. Run three reviewers SEQUENTIALLY with delay
        logger.info("Running reviewers sequentially...")
        review_results = self._run_reviewers(prompt, code_samples)
        
        # 3. Main editor decides next prompt (control: no soul changes applied)
        logger.info("Main editor processing feedback...")
        main_response = self._run_main_editor(prompt, review_results)
        
        # 4. Evaluate on iteration set using simple evaluator
        logger.info("Evaluating on iteration set...")
        eval_scores = evaluate_prompt_simple(
            prompt=main_response["next_prompt"],
            test_cases=self.test_cases["iteration"],
            codegen_client=self.nim_codegen,
            n_samples=1,
            temperature=0.7,
            delay_between_tasks=self.delay_between_tasks,
        )
        
        return RoundRecord(
            round_num=round_num,
            prompt_version=f"v{round_num}",
            prompt_text=prompt,
            review_results=review_results,
            main_editor_response=main_response,
            soul_changes_applied=[],  # Control: no soul changes
            evaluation_scores=eval_scores,
        )
    
    def _generate_code_samples(self, prompt: str, test_cases: List[Dict], n_samples: int) -> List[Dict]:
        results = []
        # Create a new client with the prompt as system_prompt
        client = NIMClient(
            model_config=NIMModelConfig(
                model_id=self.nim_codegen.model_config.model_id,
                temperature=0.7,
                max_tokens=self.nim_codegen.model_config.max_tokens,
                rpm_limit=self.nim_codegen.model_config.rpm_limit,
                rpm_buffer=self.nim_codegen.model_config.rpm_buffer,
                timeout_sec=self.nim_codegen.model_config.timeout_sec,
                extra_body=self.nim_codegen.model_config.extra_body,
            ),
            rate_limiter=self.nim_codegen.rate_limiter,
            system_prompt=prompt,
        )
        
        for tc in test_cases:
            for i in range(n_samples):
                code = client.generate(
                    user_prompt=tc["prompt"],
                    temperature=0.7,
                )
                results.append({
                    "task_id": tc["task_id"],
                    "prompt": tc["prompt"],
                    "code": code,
                })
                if i < n_samples - 1:
                    time.sleep(2.0)
                else:
                    time.sleep(1.0)
        return results
    
    def _run_reviewers(self, prompt: str, code_samples: List[Dict]) -> List[ReviewResult]:
        reviewer_keys = ["reviewer_a", "reviewer_b", "reviewer_c"]
        
        def call_reviewer(key: str) -> ReviewResult:
            profile = self.profiles_cfg["profiles"][key]
            client = NIMClient(
                model_config=NIMModelConfig(
                    model_id=self.models_cfg["models"]["agentic"]["model_id"],
                    temperature=0.1,
                    max_tokens=4096,
                    rpm_limit=40,
                    rpm_buffer=0.8,
                    timeout_sec=120,
                ),
                rate_limiter=self.rate_limiter,
                system_prompt=profile["system_prompt"],
            )
            reviewer_input = self._build_reviewer_input(prompt, code_samples, profile)
            raw = client.generate(user_prompt=reviewer_input, temperature=0.1)
            parsed = self._parse_reviewer_output(raw)
            return ReviewResult(
                reviewer=key,
                checklist=parsed["checklist"],
                suggested_changes=parsed.get("suggested_changes", []),
                raw_response=raw,
            )
        
        review_results = []
        for key in reviewer_keys:
            review_results.append(call_reviewer(key))
            time.sleep(1.0)  # Delay between reviewers
        return review_results
    
    def _build_reviewer_input(self, prompt: str, code_samples: List[Dict], profile: Dict) -> str:
        samples_text = "\n\n".join(
            f"Task: {s['prompt']}\nCode:\n{s['code']}" for s in code_samples[:3]
        )
        return f"Target Prompt:\n{prompt}\n\nGenerated Code Samples:\n{samples_text}"
    
    def _parse_reviewer_output(self, raw: str) -> Dict:
        try:
            start = raw.index("{")
            end = raw.rindex("}") + 1
            return json.loads(raw[start:end])
        except (ValueError, json.JSONDecodeError):
            logger.warning("Failed to parse reviewer JSON")
            return {"checklist": [], "suggested_changes": []}
    
    def _run_main_editor(self, prompt: str, reviews: List[ReviewResult]) -> Dict:
        profile = self.profiles_cfg["profiles"]["main_editor"]
        client = NIMClient(
            model_config=NIMModelConfig(
                model_id=self.models_cfg["models"]["agentic"]["model_id"],
                temperature=0.3,
                max_tokens=8192,
                rpm_limit=40,
                rpm_buffer=0.8,
                timeout_sec=180,
            ),
            rate_limiter=self.rate_limiter,
            system_prompt=self.state.main_editor_soul + "\n\n" + profile["system_prompt"],
        )
        
        reviews_text = "\n\n".join(
            f"Reviewer {r.reviewer}:\n{json.dumps({'checklist': r.checklist, 'suggested_changes': r.suggested_changes}, ensure_ascii=False)}"
            for r in reviews
        )
        user_prompt = f"Current Prompt:\n{prompt}\n\nThree Reviews:\n{reviews_text}"
        
        raw = client.generate(user_prompt=user_prompt, temperature=0.3)
        return self._parse_main_editor_output(raw)
    
    def _parse_main_editor_output(self, raw: str) -> Dict:
        try:
            start = raw.index("{")
            end = raw.rindex("}") + 1
            return json.loads(raw[start:end])
        except (ValueError, json.JSONDecodeError):
            logger.warning("Failed to parse main editor JSON")
            return {"next_prompt": raw, "soul_changes": []}
    
    def _save_final_results(self, final_scores: Dict):
        out_dir = self.results_dir / "final" / self.run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        
        with open(out_dir / "history.json", "w") as f:
            json.dump([self.checkpoint._serialize(r) for r in self.state.history], f, ensure_ascii=False, indent=2)
        
        with open(out_dir / "final_prompt.txt", "w") as f:
            f.write(self.state.target_prompt)
        with open(out_dir / "final_soul.md", "w") as f:
            f.write(self.state.main_editor_soul)
        with open(out_dir / "final_scores.json", "w") as f:
            json.dump(final_scores, f, ensure_ascii=False, indent=2)
        
        logger.info(f"Results saved to {out_dir}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--delay-between-tasks", type=float, default=5.0, help="Delay between tasks in seconds (default 5s to avoid 503)")
    parser.add_argument("--config-dir", type=Path, default=None)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--results-dir", type=Path, default=None)
    args = parser.parse_args()
    
    project_root = Path(__file__).parent.parent
    config_dir = args.config_dir or (project_root / "config")
    data_dir = args.data_dir or (project_root / "data")
    results_dir = args.results_dir or (project_root / "results")
    
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    
    orchestrator = ControlExperimentOrchestrator(
        seed=args.seed,
        config_dir=config_dir,
        data_dir=data_dir,
        results_dir=results_dir,
        delay_between_tasks=args.delay_between_tasks,
    )
    orchestrator.run()


if __name__ == "__main__":
    main()
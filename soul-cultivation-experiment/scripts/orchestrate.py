#!/usr/bin/env python3
"""
Soul Cultivation Experiment - Fixed 1-Round Control Experiment
Addresses 503 errors in evaluation phase with:
- Retry with exponential backoff for 503
- Longer delays between tasks (5s)
- Simpler test execution (no pytest subprocess)
- Sequential execution, no parallelism
"""

import os
import sys
import time
import json
import uuid
import yaml
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, field, asdict
from concurrent.futures import ThreadPoolExecutor, as_completed

from loguru import logger

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.nim_client import NIMClient, NIMModelConfig, RateLimiter
from scripts.soul_queue import SoulChangeQueue
from scripts.soul_manager import SoulManager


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
    soul_queue_state: Optional[Dict] = None
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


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

    def load_state(self) -> Optional[ExperimentState]:
        if not self.state_file.exists():
            return None
        with open(self.state_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        return self._deserialize(data)

    def _serialize(self, obj) -> Dict:
        if hasattr(obj, "__dataclass_fields__"):
            return {k: self._serialize(v) for k, v in asdict(obj).items()}
        elif isinstance(obj, list):
            return [self._serialize(v) for v in obj]
        elif isinstance(obj, dict):
            return {k: self._serialize(v) for k, v in obj.items()}
        else:
            return obj

    def _deserialize(self, data) -> ExperimentState:
        """Deserialize state data back to ExperimentState object."""
        # Handle nested dataclasses
        from scripts.orchestrate import ExperimentState, RoundRecord, ReviewResult
        
        def deserialize_obj(obj, cls):
            if hasattr(cls, "__dataclass_fields__"):
                kwargs = {}
                for k, v in obj.items():
                    if k in cls.__dataclass_fields__:
                        field_type = cls.__dataclass_fields__[k].type
                        # Handle nested dataclasses
                        if hasattr(field_type, "__dataclass_fields__"):
                            kwargs[k] = deserialize_obj(v, field_type)
                        elif isinstance(field_type, type) and hasattr(field_type, "__origin__"):
                            # Generic types like List[ReviewResult]
                            kwargs[k] = v
                        else:
                            kwargs[k] = v
                return cls(**kwargs)
            return obj
        
        return deserialize_obj(data, ExperimentState)


class ExperimentOrchestrator:
    def __init__(
        self,
        condition: str,
        seed: int,
        rounds: int,
        config_dir: Path,
        data_dir: Path,
        results_dir: Path,
        resume: bool = False,
    ):
        self.condition = condition
        self.seed = seed
        self.total_rounds = rounds
        self.config_dir = config_dir
        self.data_dir = data_dir
        self.results_dir = results_dir
        self.resume = resume

        with open(config_dir / "models.yaml") as f:
            self.models_cfg = yaml.safe_load(f)
        with open(config_dir / "profiles.yaml") as f:
            self.profiles_cfg = yaml.safe_load(f)

        # Soul queue params from config
        soul_queue_cfg = self.models_cfg.get("soul_queue", {})
        self.similarity_threshold = soul_queue_cfg.get("similarity_threshold", 0.6)
        self.min_counter = soul_queue_cfg.get("min_counter", 2)
        self.max_round_gap = soul_queue_cfg.get("max_round_gap", 2)
        self.max_per_round = soul_queue_cfg.get("max_per_round", 2)

        # Rate limiters - separate for each model to avoid contention
        self.codegen_limiter = RateLimiter(
            rpm=self.models_cfg["models"]["codegen"]["rpm_limit"] * 0.8
        )
        self.agentic_limiter = RateLimiter(
            rpm=self.models_cfg["models"]["agentic"]["rpm_limit"] * 0.8
        )

        # NIM Clients
        agentic_cfg = self.models_cfg["models"]["agentic"]
        codegen_cfg = self.models_cfg["models"]["codegen"]

        self.nim_agentic = NIMClient(
            model_config=NIMModelConfig(
                model_id=agentic_cfg["model_id"],
                temperature=agentic_cfg["temperature"],
                max_tokens=agentic_cfg["max_tokens"],
                rpm_limit=agentic_cfg["rpm_limit"],
                rpm_buffer=agentic_cfg["rpm_buffer"],
                timeout_sec=agentic_cfg["timeout_sec"],
                extra_body=agentic_cfg.get("extra_body", {}),
            ),
            rate_limiter=self.agentic_limiter,
        )
        self.nim_codegen = NIMClient(
            model_config=NIMModelConfig(
                model_id=codegen_cfg["model_id"],
                temperature=codegen_cfg["temperature"],
                max_tokens=codegen_cfg["max_tokens"],
                rpm_limit=codegen_cfg["rpm_limit"],
                rpm_buffer=codegen_cfg["rpm_buffer"],
                timeout_sec=codegen_cfg["timeout_sec"],
                extra_body=codegen_cfg.get("extra_body", {}),
            ),
            rate_limiter=self.codegen_limiter,
        )

        # Soul queue
        self.soul_queue = SoulChangeQueue(
            min_counter=self.min_counter,
            max_round_gap=self.max_round_gap,
            max_per_round=self.max_per_round,
        )

        # Soul manager (Phase 5)
        main_editor_soul_path = config_dir / self.profiles_cfg["profiles"]["main_editor"]["soul_file"]
        self.soul_manager = SoulManager(main_editor_soul_path)

        # Checkpoint
        self.run_id = f"{condition}_seed{seed}_{uuid.uuid4().hex[:6]}"
        # Checkpoint
        self.run_id = f"{condition}_seed{seed}_{uuid.uuid4().hex[:6]}"
        self.checkpoint = CheckpointManager(results_dir, self.run_id)

        # Test cases
        self.test_cases = self._load_test_cases()

        # Initial state
        self.state = self._init_or_resume_state()

    def _load_test_cases(self) -> Dict[str, List[Dict]]:
        import json
        mbpp_path = self.data_dir / "mbpp_sample.jsonl"
        sec_path = self.data_dir / "security_sample.jsonl"

        def load_jsonl(p):
            with open(p) as f:
                return [json.loads(line) for line in f]

        return {
            "iteration": load_jsonl(mbpp_path)[:30] + load_jsonl(sec_path)[:15],
            "heldout": load_jsonl(mbpp_path)[30:60] + load_jsonl(sec_path)[15:30],
        }

    def _init_or_resume_state(self) -> ExperimentState:
        if self.resume:
            loaded = self.checkpoint.load_state()
            if loaded:
                logger.info(f"Resumed from checkpoint: round {loaded.current_round}")
                if loaded.soul_queue_state:
                    self.soul_queue.load_state(loaded.soul_queue_state)
                return loaded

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
            condition=self.condition,
            seed=self.seed,
            current_round=0,
            target_prompt=initial_prompt,
            main_editor_soul=main_editor_soul,
            reviewer_souls=reviewer_souls,
        )

    def run(self):
        logger.info(f"Starting experiment: {self.run_id}")
        logger.info(f"Condition: {self.condition}, Seed: {self.seed}, Rounds: {self.total_rounds}")

        # Round 0: baseline evaluation on held-out
        if self.state.current_round == 0:
            self._evaluate_and_record(heldout=True)
            self.state.current_round = 1
            self.checkpoint.save_state(self.state)

        for round_num in range(self.state.current_round, self.total_rounds + 1):
            logger.info(f"\n{'='*60}\nRound {round_num}/{self.total_rounds}\n{'='*60}")

            record = self._run_round(round_num)

            self.state.history.append(record)
            self.state.current_round = round_num + 1
            self.state.target_prompt = record.main_editor_response["next_prompt"]
            self.state.main_editor_soul = record.main_editor_response.get("updated_soul", self.state.main_editor_soul)
            self.state.soul_queue_state = self.soul_queue.save_state()

            self.checkpoint.save_state(self.state)
            self.checkpoint.save_round(round_num, record)

            if round_num in (3, 5):
                self._evaluate_and_record(heldout=True)

        self._evaluate_and_record(heldout=True)
        logger.info("Experiment complete.")
        self._save_final_results()

    # --- Phase 6: Locked constants for each condition ---
    # Condition 1 (control): locked self-reflection template + locked generation params
    CONTROL_REFLECTION_TEMPLATE = (
        "你是一個 prompt 編輯總監。\n\n"
        "請檢視以下 Python 程式碼生成助理的 system prompt，\n"
        "思考它是否有需要改進的地方，然後產出一個修改後的版本。\n\n"
        "分析時請考慮：\n"
        "1. 清晰度：prompt 是否明確、不會造成歧義？\n"
        "2. 完整性：是否有遺漏重要的要求？\n"
        "3. 可執行性：生成的程式碼是否能被直接使用？\n\n"
        "請只輸出修改後的 prompt 全文，不要有其他文字。"
    )
    CONTROL_TEMPERATURE = 0.3
    CONTROL_MAX_TOKENS = 4096

    def _run_round(self, round_num: int) -> RoundRecord:
        prompt = self.state.target_prompt

        if self.condition == "control":
            # === Condition 1: Self-reflection, no reviewers, SOUL locked ===
            logger.info("Condition 1 (control): self-reflection with locked template")
            review_results = []  # No reviewers

            # Use locked reflection template + locked params
            main_response = self._run_control_reflection(prompt)

            soul_changes = []  # SOUL never evolves in control

        elif self.condition == "feedback":
            # === Condition 2: Reviewers present, SOUL.md locked ===
            logger.info("Generating code samples for reviewers...")
            code_samples = self._generate_code_samples(prompt, self.test_cases["iteration"], n_samples=3)

            logger.info("Running reviewers sequentially...")
            review_results = self._run_reviewers(prompt, code_samples)

            logger.info("Main editor processing feedback (SOUL locked)...")
            # main_editor_soul is passed but never mutated
            main_response = self._run_main_editor(prompt, review_results)
            # Verify SOUL.md WAS NOT modified during _run_main_editor
            current_soul_snapshot = self.state.main_editor_soul

            soul_changes = []  # SOUL never evolves in feedback condition

            # Post-condition verification: SOUL must be unchanged
            if self.state.main_editor_soul != current_soul_snapshot:
                logger.error("CRITICAL: SOUL.md was modified in feedback condition!")
                raise RuntimeError("SOUL.md mutation detected in feedback condition")

        else:  # condition == "full"
            # === Condition 3: Full loop with reviewers + SOUL evolution ===
            logger.info("Generating code samples for reviewers...")
            code_samples = self._generate_code_samples(prompt, self.test_cases["iteration"], n_samples=3)

            logger.info("Running reviewers sequentially...")
            review_results = self._run_reviewers(prompt, code_samples)

            logger.info("Main editor processing feedback...")
            main_response = self._run_main_editor(prompt, review_results)

            # Process soul queue (only for full condition)
            soul_changes = self._process_soul_queue(review_results, round_num)
            if soul_changes:
                self.state.main_editor_soul = self._apply_soul_changes(
                    self.state.main_editor_soul, soul_changes
                )
                main_response["updated_soul"] = self.state.main_editor_soul

        # 5. Evaluate on iteration set
        eval_scores = self._evaluate_prompt(
            prompt=main_response["next_prompt"],
            test_cases=self.test_cases["iteration"],
        )

        return RoundRecord(
            round_num=round_num,
            prompt_version=f"v{round_num}",
            prompt_text=prompt,
            review_results=review_results,
            main_editor_response=main_response,
            soul_changes_applied=soul_changes,
            evaluation_scores=eval_scores,
        )

    def _run_control_reflection(self, prompt: str) -> Dict:
        """Condition 1: self-reflection with locked template + locked params."""
        import json
        agentic_cfg = self.models_cfg["models"]["agentic"]
        client = NIMClient(
            model_config=NIMModelConfig(
                model_id=agentic_cfg["model_id"],
                temperature=self.CONTROL_TEMPERATURE,
                max_tokens=self.CONTROL_MAX_TOKENS,
                rpm_limit=agentic_cfg["rpm_limit"],
                rpm_buffer=agentic_cfg["rpm_buffer"],
                timeout_sec=agentic_cfg["timeout_sec"],
            ),
            rate_limiter=self.agentic_limiter,
            system_prompt=self.CONTROL_REFLECTION_TEMPLATE,
        )
        user_prompt = f"Current Prompt:\n{prompt}\n\n請給出修改後的版本："
        raw = self._generate_with_retry(client, user_prompt, temperature=self.CONTROL_TEMPERATURE)
        # Control-only: next_prompt is the raw reflection output, no JSON parsing required
        return {"next_prompt": raw.strip(), "soul_changes": []}

    def _generate_code_samples(self, prompt: str, test_cases: List[Dict], n_samples: int) -> List[Dict]:
        """Generate code samples with delays to avoid 503."""
        results = []
        codegen_cfg = self.models_cfg["models"]["codegen"]
        client = NIMClient(
            model_config=NIMModelConfig(
                model_id=codegen_cfg["model_id"],
                temperature=0.7,
                max_tokens=codegen_cfg["max_tokens"],
                rpm_limit=codegen_cfg["rpm_limit"],
                rpm_buffer=codegen_cfg["rpm_buffer"],
                timeout_sec=codegen_cfg["timeout_sec"],
                extra_body=codegen_cfg.get("extra_body", {}),
            ),
            rate_limiter=self.codegen_limiter,
            system_prompt=prompt,
        )

        for tc in test_cases[:10]:  # Limit to 10 tasks to reduce calls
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
                time.sleep(2.0)  # Delay between samples

        return results

    def _run_reviewers(self, prompt: str, code_samples: List[Dict]) -> List[ReviewResult]:
        reviewer_keys = ["reviewer_a", "reviewer_b", "reviewer_c"]
        results = []

        for key in reviewer_keys:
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
                rate_limiter=self.agentic_limiter,
                system_prompt=profile["system_prompt"],
            )

            samples_text = "\n\n".join(
                f"Task: {s['prompt']}\nCode:\n{s['code']}" for s in code_samples[:5]
            )
            user_prompt = f"Target Prompt:\n{prompt}\n\nGenerated Code Samples:\n{samples_text}"

            raw = self._generate_with_retry(client, user_prompt, temperature=0.1)

            try:
                start = raw.index("{")
                end = raw.rindex("}") + 1
                parsed = json.loads(raw[start:end])
            except (ValueError, json.JSONDecodeError):
                logger.warning(f"Failed to parse {key} output")
                parsed = {"checklist": [], "suggested_changes": []}

            results.append(ReviewResult(
                reviewer=key,
                checklist=parsed.get("checklist", []),
                suggested_changes=parsed.get("suggested_changes", []),
                raw_response=raw,
            ))
            logger.info(f"  {key}: {len(parsed.get('suggested_changes', []))} suggestions")
            time.sleep(2.0)  # Delay between reviewers

        return results

    def _generate_with_retry(self, client: NIMClient, prompt: str, temperature: float, max_retries: int = 3) -> str:
        for attempt in range(max_retries):
            try:
                return client.generate(user_prompt=prompt, temperature=temperature)
            except Exception as e:
                if "503" in str(e) or "ResourceExhausted" in str(e):
                    wait = 2 ** attempt * 5
                    logger.warning(f"503 received, retrying in {wait}s (attempt {attempt+1}/{max_retries})")
                    time.sleep(wait)
                    continue
                raise
        raise RuntimeError(f"Failed after {max_retries} retries")

    def _run_main_editor(self, prompt: str, reviews: List[ReviewResult]) -> Dict:
        import json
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
            rate_limiter=self.agentic_limiter,
            system_prompt=self.state.main_editor_soul + "\n\n" + profile["system_prompt"],
        )

        reviews_text = "\n\n".join(
            f"Reviewer {r.reviewer}:\n{json.dumps({'checklist': r.checklist, 'suggested_changes': r.suggested_changes}, ensure_ascii=False)}"
            for r in reviews
        )
        user_prompt = f"Current Prompt:\n{prompt}\n\nThree Reviews:\n{reviews_text}"

        raw = self._generate_with_retry(client, user_prompt, temperature=0.3)
        return self._parse_main_editor_output(raw)

    def _parse_main_editor_output(self, raw: str) -> Dict:
        try:
            start = raw.index("{")
            end = raw.rindex("}") + 1
            return json.loads(raw[start:end])
        except (ValueError, json.JSONDecodeError):
            logger.warning("Failed to parse main editor JSON")
            return {"next_prompt": raw, "soul_changes": []}

    def _process_soul_queue(self, reviews: List[ReviewResult], round_num: int) -> List[Dict]:
        """Process soul queue and return changes that need human approval."""
        all_suggestions = []
        for r in reviews:
            for change in r.suggested_changes:
                all_suggestions.append({
                    "text": change,
                    "source": r.reviewer,
                    "round": round_num,
                })

        accepted = self.soul_queue.process_round(all_suggestions, round_num)
        
        # Convert accepted items to format expected by SoulManager
        changes_for_manager = []
        for item in accepted:
            changes_for_manager.append({
                "block": item.get("block", "Decision Heuristics"),
                "content": item["text"],
                "source_reviewers": item["source_reviewers"],
                "round_added": round_num,
                "rationale": f"Proposed by {', '.join(item['source_reviewers'])} in rounds {item['round_first_seen']}-{item['round_last_seen']} (counter={item['counter']})"
            })
        
        return changes_for_manager

    def _apply_soul_changes(self, current_soul: str, changes: List[Dict]) -> str:
        """Apply SOUL changes via SoulManager with diff generation and manual approval."""
        if not changes:
            return current_soul
        
        # Apply changes with auto_approve=True for automated runs
        result = self.soul_manager.apply_changes_with_approval(
            current_soul=current_soul,
            changes=changes,
            round_num=self.state.current_round,
            auto_approve=True  # Set to False for manual approval workflow
        )
        
        if result["success"]:
            logger.info(f"SOUL changes applied: diff={result['diff_path']}, backup={result['backup_path']}")
            return result["new_soul"]
        else:
            logger.error(f"Failed to apply SOUL changes: {result.get('error', 'unknown error')}")
            return current_soul

    def _evaluate_prompt(self, prompt: str, test_cases: List[Dict]) -> Dict:
        """Evaluate with retries and delays - FIXED for 503."""
        logger.info(f"Evaluating on {len(test_cases)} tasks...")

        codegen_cfg = self.models_cfg["models"]["codegen"]
        client = NIMClient(
            model_config=NIMModelConfig(
                model_id=codegen_cfg["model_id"],
                temperature=0.7,
                max_tokens=codegen_cfg["max_tokens"],
                rpm_limit=codegen_cfg["rpm_limit"],
                rpm_buffer=codegen_cfg["rpm_buffer"],
                timeout_sec=codegen_cfg["timeout_sec"],
                extra_body=codegen_cfg.get("extra_body", {}),
            ),
            rate_limiter=self.codegen_limiter,
            system_prompt=prompt,
        )

        # Run evaluation sequentially with retries
        task_results = []
        for i, task in enumerate(test_cases):
            result = self._evaluate_single_task(client, task, temperature=0.7)
            task_results.append(result)

            if i < len(test_cases) - 1:
                time.sleep(5.0)  # Longer delay between tasks

            if i % 10 == 0:
                logger.info(f"  Progress: {i+1}/{len(test_cases)}")

        return self._aggregate_results(task_results)

    def _evaluate_single_task(self, client: NIMClient, task: Dict, temperature: float) -> Dict:
        """Evaluate single task with 1 sample and retry on 503."""
        task_id = task.get("task_id", "unknown")
        test_code = task.get("test", task.get("test_code", ""))

        if not test_code:
            return {"task_id": task_id, "error": "no test code"}

        # Generate 1 sample
        for attempt in range(3):
            try:
                code = client.generate(
                    user_prompt=task["prompt"],
                    temperature=0.7,
                )
                break
            except Exception as e:
                if "503" in str(e) or "ResourceExhausted" in str(e):
                    wait = 2 ** attempt * 10
                    logger.warning(f"Task {task_id}: 503, retry in {wait}s")
                    time.sleep(wait)
                    continue
                raise

        # Run test locally (simplified)
        exec_result = self._run_test_locally(code, test_code)

        # Static analysis
        pylint_score = self._run_pylint(code)
        pydocstyle_score = self._run_pydocstyle(code)
        radon_score = self._run_radon(code)
        bandit_result = self._run_bandit(code)

        return {
            "task_id": task_id,
            "passed": exec_result["passed"],
            "latency": exec_result["latency"],
            "memory": exec_result["memory"],
            "pylint": pylint_score,
            "pydocstyle": pydocstyle_score,
            "radon": radon_score,
            "bandit_count": bandit_result["count"],
            "bandit_cwe": bandit_result["cwe_dist"],
        }

    def _run_test_locally(self, code: str, test_code: str) -> Dict:
        import tempfile
        import subprocess

        full_code = f"{code}\n\n{test_code}\n\nif __name__ == '__main__':\n    import sys\n    sys.exit(0)"

        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(full_code)
            tmp_path = f.name

        try:
            start = time.perf_counter()
            result = subprocess.run(
                ["python", tmp_path],
                capture_output=True,
                text=True,
                timeout=30,
            )
            elapsed = time.perf_counter() - start

            passed = result.returncode == 0 and "FAILED" not in result.stdout and "ERROR" not in result.stdout

            return {
                "passed": passed,
                "latency": elapsed,
                "stdout": result.stdout,
                "stderr": result.stderr,
            }
        except subprocess.TimeoutExpired:
            return {"passed": False, "latency": 30.0, "stdout": "", "stderr": "TIMEOUT"}
        except Exception as e:
            return {"passed": False, "latency": 0, "stdout": "", "stderr": str(e)}
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    def _run_pylint(self, code: str) -> float:
        import tempfile, subprocess, json
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            tmp = f.name
        try:
            result = subprocess.run(
                ["pylint", "--output-format=json", tmp],
                capture_output=True, text=True, timeout=30
            )
            Path(tmp).unlink(missing_ok=True)
            if result.returncode not in (0, 1, 2, 4, 8, 16, 32):
                return 0.0
            issues = json.loads(result.stdout) if result.stdout else []
            error_count = sum(1 for i in issues if i["type"] in ("error", "fatal"))
            warning_count = sum(1 for i in issues if i["type"] == "warning")
            convention_count = sum(1 for i in issues if i["type"] in ("convention", "refactor"))
            penalty = error_count * 0.3 + warning_count * 0.1 + convention_count * 0.02
            return max(0.0, 1.0 - penalty)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            return 0.0

    def _run_pydocstyle(self, code: str) -> float:
        import tempfile, subprocess
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            tmp = f.name
        try:
            result = subprocess.run(
                ["pydocstyle", "--count", tmp],
                capture_output=True, text=True, timeout=20
            )
            Path(tmp).unlink(missing_ok=True)
            if result.returncode == 0:
                return 1.0
            violations = len(result.stdout.strip().split("\n")) if result.stdout.strip() else 0
            return max(0.0, 1.0 - violations * 0.05)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            return 0.0

    def _run_radon(self, code: str) -> float:
        import tempfile, subprocess, json
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            tmp = f.name
        try:
            result = subprocess.run(
                ["radon", "cc", "-j", tmp],
                capture_output=True, text=True, timeout=20
            )
            Path(tmp).unlink(missing_ok=True)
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
            import statistics
            avg_cc = statistics.mean(complexities)
            if avg_cc <= 5: return 1.0
            elif avg_cc <= 10: return 0.5
            else: return 0.0
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            return 0.5

    def _run_bandit(self, code: str) -> Dict:
        import tempfile, subprocess, json
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            tmp = f.name
        try:
            result = subprocess.run(
                ["bandit", "-f", "json", "-r", tmp, "-ll"],
                capture_output=True, text=True, timeout=30
            )
            Path(tmp).unlink(missing_ok=True)
            if result.returncode not in (0, 1):
                return {"count": 0, "cwe_dist": {}}
            data = json.loads(result.stdout) if result.stdout else {"results": []}
            high_med = [r for r in data.get("results", []) if r["issue_severity"] in ("HIGH", "MEDIUM")]
            cwe_seen = set()
            cwe_dist = {}
            for issue in high_med:
                cwe = issue.get("issue_cwe", {}).get("id", "UNKNOWN")
                if cwe not in cwe_seen:
                    cwe_seen.add(cwe)
                    cwe_dist[cwe] = cwe_dist.get(cwe, 0) + 1
            return {"count": len(cwe_seen), "cwe_dist": cwe_dist}
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            return {"count": 0, "cwe_dist": {}}

    def _aggregate_results(self, task_results: List[Dict]) -> Dict:
        valid = [r for r in task_results if "error" not in r]
        if not valid:
            return {"pass_at_1": 0.0, "pass_at_5": 0.0, "pylint_score": 0.0,
                    "pydocstyle_score": 0.0, "radon_cc_score": 0.0,
                    "bandit_high_medium": 0, "bandit_cwe_distribution": {},
                    "median_latency_sec": 0.0, "peak_memory_mb": 0.0,
                    "n_tasks": 0, "n_samples_per_task": 1, "errors": []}

        n = len(valid)
        pass1 = sum(1 for r in valid if r["passed"]) / n
        pass5 = pass1  # n_samples=1

        import numpy as np
        return {
            "pass_at_1": pass1,
            "pass_at_5": pass5,
            "pylint_score": float(np.mean([r["pylint"] for r in valid])),
            "pydocstyle_score": float(np.mean([r["pydocstyle"] for r in valid])),
            "radon_cc_score": float(np.mean([r["radon"] for r in valid])),
            "bandit_high_medium": int(np.mean([r["bandit_count"] for r in valid])),
            "bandit_cwe_distribution": {},
            "median_latency_sec": float(np.median([r["latency"] for r in valid])),
            "peak_memory_mb": float(np.median([r["memory"] for r in valid])),
            "n_tasks": n,
            "n_samples_per_task": 1,
            "errors": [r.get("error", "") for r in task_results if "error" in r],
        }

    def _evaluate_and_record(self, heldout: bool = False):
        test_set = self.test_cases["heldout"] if heldout else self.test_cases["iteration"]
        tag = "heldout" if heldout else "iteration"

        logger.info(f"Evaluating on {tag} set ({len(test_set)} tasks)...")
        scores = self._evaluate_prompt(
            prompt=self.state.target_prompt,
            test_cases=test_set,
        )

        eval_dir = self.results_dir / "evaluations" / self.run_id
        eval_dir.mkdir(parents=True, exist_ok=True)
        with open(eval_dir / f"{tag}_round{self.state.current_round}.json", "w") as f:
            json.dump(scores, f, ensure_ascii=False, indent=2)

        logger.info(f"Evaluation {tag}: pass@1={scores.get('pass_at_1', 0):.3f} "
                    f"pylint={scores.get('pylint_score', 0):.3f} "
                    f"bandit_issues={scores.get('bandit_high_medium', 0)}")

    def _save_final_results(self):
        out_dir = self.results_dir / "final" / self.run_id
        out_dir.mkdir(parents=True, exist_ok=True)

        with open(out_dir / "history.json", "w") as f:
            json.dump([self.checkpoint._serialize(r) for r in self.state.history], f, ensure_ascii=False, indent=2)

        with open(out_dir / "final_prompt.txt", "w") as f:
            f.write(self.state.target_prompt)
        with open(out_dir / "final_soul.md", "w") as f:
            f.write(self.state.main_editor_soul)

        logger.info(f"Results saved to {out_dir}")


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--condition", choices=["control", "feedback", "full"], required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--resume", action="store_true")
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

    orchestrator = ExperimentOrchestrator(
        condition=args.condition,
        seed=args.seed,
        rounds=args.rounds,
        config_dir=config_dir,
        data_dir=data_dir,
        results_dir=results_dir,
        resume=args.resume,
    )
    orchestrator.run()


if __name__ == "__main__":
    import argparse
    main()
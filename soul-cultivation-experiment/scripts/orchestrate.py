"""
Soul Cultivation Experiment — Main Orchestration Script

Runs the 3-condition experiment (Control / Feedback-only / Full-loop) with:
- Checkpoint/resume support
- Rate limiting (RPM) with buffer
- Pending SOUL changes queue (TF-IDF similarity + counter)
- Parallel reviewer calls
- Automated evaluation (pass@k, Pylint, Bandit, Radon, efficiency)

Usage:
    python scripts/orchestrate.py --condition full --seed 42 --rounds 5
    python scripts/orchestrate.py --condition control --seed 42 --rounds 5 --resume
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
from concurrent.futures import ThreadPoolExecutor, as_completed

import yaml
import requests
from loguru import logger
from tenacity import retry, stop_after_attempt, wait_exponential_jitter, retry_if_exception_type
from tqdm import tqdm

# Local modules
sys.path.insert(0, str(Path(__file__).parent.parent))
from scripts.soul_queue import SoulChangeQueue
from scripts.evaluator import evaluate_prompt
from scripts.nim_client import NIMClient, RateLimiter


# ──────────────────────────────────────────────────────────────
# Data structures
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
    condition: str           # "control" | "feedback" | "full"
    seed: int
    current_round: int
    target_prompt: str
    main_editor_soul: str
    reviewer_souls: Dict[str, str]
    history: List[RoundRecord] = field(default_factory=list)
    soul_queue_state: Optional[Dict] = None
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


# ──────────────────────────────────────────────────────────────
# Checkpoint / Resume
# ──────────────────────────────────────────────────────────────

class CheckpointManager:
    def __init__(self, base_dir: Path, run_id: str):
        self.dir = base_dir / "checkpoints" / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        self.rounds_dir = self.dir / "rounds"
        self.rounds_dir.mkdir(exist_ok=True)

    def save_state(self, state: ExperimentState):
        """Atomically write full state."""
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

    def load_round(self, round_num: int) -> Optional[RoundRecord]:
        path = self.rounds_dir / f"round_{round_num:02d}.json"
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return self._deserialize_round(data)

    def list_completed_rounds(self) -> List[int]:
        return sorted(int(p.stem.split("_")[1]) for p in self.rounds_dir.glob("round_*.json"))

    def _serialize(self, obj) -> Dict:
        if hasattr(obj, "__dataclass_fields__"):
            return {k: self._serialize(v) for k, v in asdict(obj).items()}
        elif isinstance(obj, list):
            return [self._serialize(v) for v in obj]
        elif isinstance(obj, dict):
            return {k: self._serialize(v) for k, v in obj.items()}
        else:
            return obj

    def _deserialize(self, data: Dict) -> ExperimentState:
        # Simplified - in practice you'd use a proper deserializer
        return ExperimentState(**data)

    def _deserialize_round(self, data: Dict) -> RoundRecord:
        return RoundRecord(**data)


# ──────────────────────────────────────────────────────────────
# Main orchestration
# ──────────────────────────────────────────────────────────────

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

        # Load configs
        with open(config_dir / "models.yaml") as f:
            self.models_cfg = yaml.safe_load(f)
        with open(config_dir / "profiles.yaml") as f:
            self.profiles_cfg = yaml.safe_load(f)

        # NIM clients
        self.rate_limiter = RateLimiter(
            rpm=self.models_cfg.get("nim", {}).get("rpm_limit", 60) * 0.8  # 80% buffer
        )
        self.nim_agentic = NIMClient(
            model=self.models_cfg["nim"]["models"]["agentic"],
            rate_limiter=self.rate_limiter,
        )
        self.nim_codegen = NIMClient(
            model=self.models_cfg["nim"]["models"]["codegen"],
            rate_limiter=self.rate_limiter,
        )

        # Soul queue
        self.soul_queue = SoulChangeQueue(
            similarity_threshold=0.6,
            min_count=2,
            max_window=2,
            max_per_round=2,
        )

        # Checkpoint
        self.run_id = f"{condition}_seed{seed}_{uuid.uuid4().hex[:6]}"
        self.checkpoint = CheckpointManager(results_dir, self.run_id)

        # Load test cases
        self.test_cases = self._load_test_cases()

        # Initial state
        self.state = self._init_or_resume_state()

    def _load_test_cases(self) -> Dict[str, List[Dict]]:
        """Load MBPP + PythonSecurityEval samples."""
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
                # Restore soul queue
                if loaded.soul_queue_state:
                    self.soul_queue.load_state(loaded.soul_queue_state)
                return loaded

        # Fresh start
        initial_prompt = (
            "你是一個 Python 程式設計助理。使用者會描述一個需求，\n"
            "請直接寫出對應的 Python 函式，盡量正確、好讀。"
        )

        # Load initial SOULs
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

        # Main loop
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

            # Held-out evaluation at rounds 3 and 5 (per design)
            if round_num in (3, 5):
                self._evaluate_and_record(heldout=True)

        # Final held-out evaluation
        self._evaluate_and_record(heldout=True)
        logger.info("Experiment complete.")
        self._save_final_results()

    def _run_round(self, round_num: int) -> RoundRecord:
        prompt = self.state.target_prompt

        # 1. Generate code samples for reviewers to inspect (iteration set)
        logger.info("Generating code samples for reviewers...")
        code_samples = self._generate_code_samples(prompt, self.test_cases["iteration"], n_samples=3)

        # 2. Run three reviewers in parallel
        logger.info("Running reviewers...")
        review_results = self._run_reviewers(prompt, code_samples)

        # 3. Main editor decides next prompt + soul changes
        logger.info("Main editor processing feedback...")
        main_response = self._run_main_editor(prompt, review_results)

        # 4. Process soul queue (feedback-only condition skips this)
        soul_changes = []
        if self.condition == "full":
            soul_changes = self._process_soul_queue(review_results, round_num)
            if soul_changes:
                # Apply changes to main editor soul (with human-in-the-loop checkpoint)
                self.state.main_editor_soul = self._apply_soul_changes(
                    self.state.main_editor_soul, soul_changes
                )
                main_response["updated_soul"] = self.state.main_editor_soul

        # 5. Evaluate on iteration set (every round)
        eval_scores = evaluate_prompt(
            prompt=main_response["next_prompt"],
            test_cases=self.test_cases["iteration"],
            codegen_client=self.nim_codegen,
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

    def _generate_code_samples(self, prompt: str, test_cases: List[Dict], n_samples: int) -> List[Dict]:
        """Generate n_samples per test case using codegen model."""
        results = []
        for tc in test_cases:
            for _ in range(n_samples):
                code = self.nim_codegen.generate(
                    system_prompt=prompt,
                    user_prompt=tc["prompt"],
                    temperature=0.7,
                )
                results.append({"task_id": tc["task_id"], "prompt": tc["prompt"], "code": code})
        return results

    def _run_reviewers(self, prompt: str, code_samples: List[Dict]) -> List[ReviewResult]:
        """Call three reviewers in parallel."""
        reviewer_keys = ["reviewer_a", "reviewer_b", "reviewer_c"]

        def call_reviewer(key: str) -> ReviewResult:
            profile = self.profiles_cfg["profiles"][key]
            client = NIMClient(
                model=self.models_cfg["nim"]["models"]["agentic"],
                rate_limiter=self.rate_limiter,
                system_prompt=profile["system_prompt"],
            )
            # Build reviewer input: prompt + code samples
            reviewer_input = self._build_reviewer_input(prompt, code_samples, profile)
            raw = client.generate(user_prompt=reviewer_input, temperature=0.1)
            parsed = self._parse_reviewer_output(raw)
            return ReviewResult(
                reviewer=key,
                checklist=parsed["checklist"],
                suggested_changes=parsed.get("suggested_changes", []),
                raw_response=raw,
            )

        with ThreadPoolExecutor(max_workers=3) as ex:
            futures = {ex.submit(call_reviewer, k): k for k in reviewer_keys}
            results = []
            for fut in as_completed(futures):
                results.append(fut.result())
        return results

    def _build_reviewer_input(self, prompt: str, code_samples: List[Dict], profile: Dict) -> str:
        # Compact representation for reviewer
        samples_text = "\n\n".join(
            f"Task: {s['prompt']}\nCode:\n{s['code']}" for s in code_samples[:5]  # limit context
        )
        return f"Target Prompt:\n{prompt}\n\nGenerated Code Samples:\n{samples_text}"

    def _parse_reviewer_output(self, raw: str) -> Dict:
        # Extract JSON from response
        try:
            start = raw.index("{")
            end = raw.rindex("}") + 1
            return json.loads(raw[start:end])
        except (ValueError, json.JSONDecodeError):
            logger.warning("Failed to parse reviewer JSON, returning empty")
            return {"checklist": [], "suggested_changes": []}

    def _run_main_editor(self, prompt: str, reviews: List[ReviewResult]) -> Dict:
        profile = self.profiles_cfg["profiles"]["main_editor"]
        client = NIMClient(
            model=self.models_cfg["nim"]["models"]["agentic"],
            rate_limiter=self.rate_limiter,
            system_prompt=self.state.main_editor_soul + "\n\n" + profile["system_prompt"],
        )

        # Build input with all three reviews
        reviews_text = "\n\n".join(
            f"Reviewer {r.reviewer}:\n{json.dumps(dict(checklist=r.checklist, suggested_changes=r.suggested_changes), ensure_ascii=False)}"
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

    def _process_soul_queue(self, reviews: List[ReviewResult], round_num: int) -> List[Dict]:
        """Feed all suggested_changes into queue, return accepted changes for this round."""
        all_suggestions = []
        for r in reviews:
            for change in r.suggested_changes:
                all_suggestions.append({
                    "text": change,
                    "source": r.reviewer,
                    "round": round_num,
                })

        accepted = self.soul_queue.process_round(all_suggestions, round_num)
        return accepted

    def _apply_soul_changes(self, current_soul: str, changes: List[Dict]) -> str:
        """Apply accepted changes to SOUL.md blocks. Human-in-the-loop would go here."""
        # For now, auto-apply with diff logging
        lines = current_soul.split("\n")
        for ch in changes:
            block = ch["block"]
            content = ch["content"]
            # Simple append to block (real impl would parse sections)
            marker = f"## {block}"
            for i, line in enumerate(lines):
                if line.strip() == marker:
                    lines.insert(i + 1, f"- {content}")
                    break
        return "\n".join(lines)

    def _evaluate_and_record(self, heldout: bool = False):
        """Run full evaluation suite on current prompt."""
        test_set = self.test_cases["heldout"] if heldout else self.test_cases["iteration"]
        tag = "heldout" if heldout else "iteration"

        logger.info(f"Evaluating on {tag} set ({len(test_set)} tasks)...")
        scores = evaluate_prompt(
            prompt=self.state.target_prompt,
            test_cases=test_set,
            codegen_client=self.nim_codegen,
        )

        # Save evaluation
        eval_dir = self.results_dir / "evaluations" / self.run_id
        eval_dir.mkdir(parents=True, exist_ok=True)
        with open(eval_dir / f"{tag}_round{self.state.current_round}.json", "w") as f:
            json.dump(scores, f, ensure_ascii=False, indent=2)

        logger.info(f"Evaluation {tag}: pass@1={scores.get('pass_at_1'):.3f} "
                    f"pass@5={scores.get('pass_at_5'):.3f} "
                    f"pylint={scores.get('pylint_score'):.3f} "
                    f"bandit_issues={scores.get('bandit_high_medium')}")

    def _save_final_results(self):
        out_dir = self.results_dir / "final" / self.run_id
        out_dir.mkdir(parents=True, exist_ok=True)

        # Full history
        with open(out_dir / "history.json", "w") as f:
            json.dump([self.checkpoint._serialize(r) for r in self.state.history], f, ensure_ascii=False, indent=2)

        # Final prompt + soul
        with open(out_dir / "final_prompt.txt", "w") as f:
            f.write(self.state.target_prompt)
        with open(out_dir / "final_soul.md", "w") as f:
            f.write(self.state.main_editor_soul)

        logger.info(f"Results saved to {out_dir}")


# ──────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--condition", choices=["control", "feedback", "full"], required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--config-dir", type=Path, default=Path("../config"))
    parser.add_argument("--data-dir", type=Path, default=Path("../data"))
    parser.add_argument("--results-dir", type=Path, default=Path("../results"))
    args = parser.parse_args()

    logger.remove()
    logger.add(sys.stderr, level="INFO")

    orchestrator = ExperimentOrchestrator(
        condition=args.condition,
        seed=args.seed,
        rounds=args.rounds,
        config_dir=args.config_dir,
        data_dir=args.data_dir,
        results_dir=args.results_dir,
        resume=args.resume,
    )
    orchestrator.run()


if __name__ == "__main__":
    main()
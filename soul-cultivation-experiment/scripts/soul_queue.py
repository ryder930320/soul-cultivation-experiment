"""
Pending SOUL Changes Queue

Implements the deterministic queue mechanism from the design doc:
- TF-IDF cosine similarity > threshold → same cluster
- Counter increments per round per reviewer
- Items with counter >= N within M rounds are "eligible"
- Main editor picks top-K eligible items per round
- Accepted items removed from queue but archived
"""

import json
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional, Any
from collections import defaultdict

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


@dataclass
class PendingChange:
    """A candidate SOUL change waiting for consensus."""
    id: str
    text: str                           # The suggested change text
    source_reviewers: List[str]         # Reviewers who proposed this
    round_first_seen: int               # Round when first appeared
    round_last_seen: int                # Most recent round
    counter: int = 1                    # Number of rounds proposed
    cluster_id: int = -1                # TF-IDF cluster assignment
    accepted: bool = False              # Whether written to SOUL
    accepted_round: Optional[int] = None
    block: str = "Decision Heuristics"  # Target SOUL block

    def to_dict(self) -> Dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict) -> "PendingChange":
        return cls(**data)


class SoulChangeQueue:
    """
    Deterministic queue for SOUL.md evolution.

    Parameters (from design doc, Section 3.1):
    - similarity_threshold: TF-IDF cosine similarity to consider same cluster (default 0.6)
    - min_counter: Minimum counter to become eligible (default 2)
    - max_round_gap: Max rounds between first and last sighting (default 2)
    - max_per_round: Max items main editor can accept per round (default 2)
    """

    def __init__(
        self,
        similarity_threshold: float = 0.6,
        min_counter: int = 2,
        max_round_gap: int = 2,
        max_per_round: int = 2,
    ):
        self.similarity_threshold = similarity_threshold
        self.min_counter = min_counter
        self.max_round_gap = max_round_gap
        self.max_per_round = max_per_round

        self.items: Dict[str, PendingChange] = {}      # id -> PendingChange
        self.next_cluster_id = 0
        self.vectorizer = TfidfVectorizer(max_features=500, stop_words="english")
        self._fitted = False

        # For calibration: store all texts seen per round
        self.round_texts: Dict[int, List[str]] = defaultdict(list)

    def add_suggestions(self, suggestions: List[str], reviewers: List[str], round_num: int):
        """Process new suggested_changes from reviewers this round."""
        if not suggestions:
            return

        # Record texts for potential calibration
        for text in suggestions:
            self.round_texts[round_num].append(text)

        # Fit vectorizer on all historical texts if needed
        all_texts = [item.text for item in self.items.values()] + suggestions
        if len(all_texts) >= 2:
            self.vectorizer.fit(all_texts)
            self._fitted = True

        # Get embeddings for new suggestions
        new_vecs = self.vectorizer.transform(suggestions) if self._fitted else None
        existing_vecs = self.vectorizer.transform([item.text for item in self.items.values()]) if self._fitted and self.items else None

        for idx, (text, reviewer) in enumerate(zip(suggestions, reviewers)):
            matched_id = None
            matched_cluster = -1

            if self._fitted and self.items and new_vecs is not None:
                # Compare against existing items
                sims = cosine_similarity(new_vecs[idx:idx+1], existing_vecs)[0]
                best_idx = int(np.argmax(sims))
                best_sim = sims[best_idx]

                if best_sim >= self.similarity_threshold:
                    matched_id = list(self.items.keys())[best_idx]
                    matched_cluster = self.items[matched_id].cluster_id

            if matched_id:
                # Same cluster → increment counter
                item = self.items[matched_id]
                item.counter += 1
                item.round_last_seen = round_num
                if reviewer not in item.source_reviewers:
                    item.source_reviewers.append(reviewer)
            else:
                # New cluster
                new_id = uuid.uuid4().hex[:8]
                new_item = PendingChange(
                    id=new_id,
                    text=text,
                    source_reviewers=[reviewer],
                    round_first_seen=round_num,
                    round_last_seen=round_num,
                    counter=1,
                    cluster_id=self.next_cluster_id,
                )
                self.next_cluster_id += 1
                self.items[new_id] = new_item

    def get_eligible(self, current_round: int) -> List[PendingChange]:
        """Return items that meet the eligibility criteria (counter >= N, round_gap <= M)."""
        eligible = []
        for item in self.items.values():
            if item.accepted:
                continue
            round_gap = item.round_last_seen - item.round_first_seen
            if item.counter >= self.min_counter and round_gap <= self.max_round_gap:
                eligible.append(item)
        # Sort by counter desc, then round_first_seen asc (older consensus first)
        eligible.sort(key=lambda x: (-x.counter, x.round_first_seen))
        return eligible[:self.max_per_round]

    def mark_accepted(self, item_ids: List[str], round_num: int, block_assignments: Dict[str, str]):
        """Mark items as accepted and assign target SOUL block."""
        for item_id in item_ids:
            if item_id in self.items:
                item = self.items[item_id]
                item.accepted = True
                item.accepted_round = round_num
                item.block = block_assignments.get(item_id, "Decision Heuristics")

    def get_state(self) -> Dict:
        """Serialize queue state for checkpoint."""
        return {
            "items": {k: v.to_dict() for k, v in self.items.items()},
            "next_cluster_id": self.next_cluster_id,
            "params": {
                "similarity_threshold": self.similarity_threshold,
                "min_counter": self.min_counter,
                "max_round_gap": self.max_round_gap,
                "max_per_round": self.max_per_round,
            },
        }

    @classmethod
    def from_state(cls, state: Dict) -> "SoulChangeQueue":
        """Restore queue from checkpoint."""
        queue = cls(
            similarity_threshold=state["params"]["similarity_threshold"],
            min_counter=state["params"]["min_counter"],
            max_round_gap=state["params"]["max_round_gap"],
            max_per_round=state["params"]["max_per_round"],
        )
        queue.next_cluster_id = state["next_cluster_id"]
        for item_data in state["items"].values():
            item = PendingChange.from_dict(item_data)
            queue.items[item.id] = item
        # Re-fit vectorizer on all texts
        if queue.items:
            all_texts = [item.text for item in queue.items.values()]
            queue.vectorizer.fit(all_texts)
            queue._fitted = True
        return queue

    def save(self, path: Path):
        """Save queue to JSON file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.get_state(), f, ensure_ascii=False, indent=2)

    @classmethod
    def load(cls, path: Path) -> "SoulChangeQueue":
        with open(path, "r", encoding="utf-8") as f:
            state = json.load(f)
        return cls.from_state(state)


def calibrate_threshold(queue: SoulChangeQueue, texts: List[str], thresholds: List[float] = [0.5, 0.6, 0.7]) -> float:
    """
    Calibration helper (design doc Section 3.1):
    Run clustering with different thresholds on warmup texts, let human pick best.
    Returns the selected threshold.
    """
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity

    vec = TfidfVectorizer(max_features=500, stop_words="english")
    if len(texts) < 2:
        return 0.6
    vec.fit(texts)
    mat = vec.transform(texts)
    sims = cosine_similarity(mat)

    print("\n=== TF-IDF Threshold Calibration ===")
    print(f"Analyzing {len(texts)} warmup suggestions...")
    for thresh in thresholds:
        clusters = 0
        assigned = set()
        for i in range(len(texts)):
            if i in assigned:
                continue
            # Find all similar to i
            cluster = [j for j in range(len(texts)) if sims[i, j] >= thresh]
            if len(cluster) > 1:
                clusters += 1
                assigned.update(cluster)
        print(f"  threshold={thresh}: {clusters} multi-item clusters formed")

    # In automated mode, pick middle; in interactive, could prompt
    selected = 0.6
    print(f"Selected threshold: {selected} (override by setting queue.similarity_threshold)")
    return selected
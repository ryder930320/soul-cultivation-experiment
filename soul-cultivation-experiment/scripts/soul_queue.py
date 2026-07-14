"""
Pending SOUL Changes Queue - Checklist ID Matching Version (V6)

Implements the deterministic queue mechanism from the design doc (Section 3.1 v2):
- Key: (reviewer_id, item_index) - fixed checklist item ID matching
- Cross-reviewer mapping table for items considered equivalent across reviewers
- Counter increments per round per reviewer/item
- Items with counter >= N within M rounds are "eligible"
- Main editor picks top-K eligible items per round
- Accepted items removed from queue but archived in history
"""

import json
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple, Set
from collections import defaultdict


@dataclass
class PendingChange:
    """A candidate SOUL change waiting for consensus."""
    id: str
    # The key used for matching: (reviewer_id, item_index)
    key: Tuple[str, int]
    # All keys that map to this pending item (for cross-reviewer merging)
    all_keys: List[Tuple[str, int]]
    text: str                           # The suggested change text
    source_reviewers: List[str]         # Reviewers who proposed this
    round_first_seen: int               # Round when first appeared
    round_last_seen: int                # Most recent round
    counter: int = 1                    # Number of rounds proposed
    accepted: bool = False              # Whether written to SOUL
    accepted_round: Optional[int] = None
    block: str = "Decision Heuristics"  # Target SOUL block

    def to_dict(self) -> Dict:
        return {
            **asdict(self),
            "key": list(self.key),
            "all_keys": [list(k) for k in self.all_keys],
        }

    @classmethod
    def from_dict(cls, data: Dict) -> "PendingChange":
        return cls(
            id=data["id"],
            key=tuple(data["key"]),
            all_keys=[tuple(k) for k in data["all_keys"]],
            text=data["text"],
            source_reviewers=data["source_reviewers"],
            round_first_seen=data["round_first_seen"],
            round_last_seen=data["round_last_seen"],
            counter=data["counter"],
            accepted=data["accepted"],
            accepted_round=data.get("accepted_round"),
            block=data.get("block", "Decision Heuristics"),
        )


@dataclass
class AcceptedRecord:
    """Historical record of an accepted SOUL change."""
    id: str
    key: Tuple[str, int]
    all_keys: List[Tuple[str, int]]
    text: str
    source_reviewers: List[str]
    round_first_seen: int
    round_last_seen: int
    counter: int
    accepted_round: int
    block: str
    accepted_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict:
        return {
            **asdict(self),
            "key": list(self.key),
            "all_keys": [list(k) for k in self.all_keys],
        }

    @classmethod
    def from_dict(cls, data: Dict) -> "AcceptedRecord":
        return cls(
            id=data["id"],
            key=tuple(data["key"]),
            all_keys=[tuple(k) for k in data["all_keys"]],
            text=data["text"],
            source_reviewers=data["source_reviewers"],
            round_first_seen=data["round_first_seen"],
            round_last_seen=data["round_last_seen"],
            counter=data["counter"],
            accepted_round=data["accepted_round"],
            block=data["block"],
            accepted_at=data.get("accepted_at", time.time()),
        )


class SoulChangeQueue:
    """
    Deterministic queue for SOUL.md evolution using checklist item ID matching.

    Parameters (from design doc, Section 3.1):
    - min_counter (N): Minimum counter to become eligible (default 2)
    - max_round_gap (M): Max rounds between first and last sighting (default 2)
    - max_per_round (K): Max items main editor can accept per round (default 2)
    - cross_reviewer_mapping: Path to JSON mapping table for cross-reviewer item equivalence
    """

    def __init__(
        self,
        min_counter: int = 2,
        max_round_gap: int = 2,
        max_per_round: int = 2,
        cross_reviewer_mapping_path: Optional[str] = None,
    ):
        self.min_counter = min_counter          # N
        self.max_round_gap = max_round_gap      # M
        self.max_per_round = max_per_round      # K
        self.items: Dict[str, PendingChange] = {}      # id -> PendingChange
        self.accepted_history: List[AcceptedRecord] = []  # Archived accepted items

        # Build cross-reviewer equivalence mapping
        self._equivalence_map: Dict[Tuple[str, int], Tuple[str, int]] = {}
        self._load_cross_reviewer_mapping(cross_reviewer_mapping_path)

    def _load_cross_reviewer_mapping(self, path: Optional[str]):
        """Load cross-reviewer equivalence pairs from JSON file."""
        if not path:
            return
        mapping_path = Path(path)
        if not mapping_path.exists():
            print(f"Warning: Cross-reviewer mapping not found at {path}")
            return

        with open(mapping_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        for pair_data in data.get("cross_reviewer_pairs", []):
            pair = pair_data["pair"]
            if len(pair) == 2:
                key1 = tuple(pair[0])
                key2 = tuple(pair[1])
                # Bidirectional mapping to canonical key (use the first as canonical)
                self._equivalence_map[key1] = key1
                self._equivalence_map[key2] = key1

    def _get_canonical_key(self, key: Tuple[str, int]) -> Tuple[str, int]:
        """Get the canonical key for a given (reviewer_id, item_index), following cross-reviewer mapping."""
        return self._equivalence_map.get(key, key)

    def _get_item_id_for_key(self, canonical_key: Tuple[str, int]) -> Optional[str]:
        """Find existing item ID that matches the canonical key (or any of its equivalent keys)."""
        for item_id, item in self.items.items():
            if item.accepted:
                continue
            # Check if this item's canonical key matches
            item_canonical = self._get_canonical_key(item.key)
            if item_canonical == canonical_key:
                return item_id
            # Also check all_keys
            for k in item.all_keys:
                if self._get_canonical_key(k) == canonical_key:
                    return item_id
        return None

    def add_suggestions(
        self,
        suggestions: List[Dict[str, Any]],
        reviewers: List[str],
        round_num: int,
    ):
        """
        Process new suggested_changes from reviewers this round.

        Args:
            suggestions: List of dicts with keys: "item_index" (int), "suggestion" (str)
            reviewers: List of reviewer IDs corresponding to each suggestion
            round_num: Current round number (1-indexed)
        """
        if not suggestions:
            return

        if len(suggestions) != len(reviewers):
            raise ValueError("suggestions and reviewers must have same length")

        for suggestion, reviewer in zip(suggestions, reviewers):
            item_index = suggestion.get("item_index")
            text = suggestion.get("suggestion", "").strip()

            if not text or item_index is None:
                continue

            key = (reviewer, item_index)
            canonical_key = self._get_canonical_key(key)

            # Check if matches existing pending item
            existing_id = self._get_item_id_for_key(canonical_key)

            if existing_id:
                # Update existing item
                item = self.items[existing_id]
                item.counter += 1
                item.round_last_seen = round_num
                if reviewer not in item.source_reviewers:
                    item.source_reviewers.append(reviewer)
                # Add this key to all_keys if not already present
                if key not in item.all_keys:
                    item.all_keys.append(key)
            else:
                # Create new pending item
                new_id = uuid.uuid4().hex[:8]
                new_item = PendingChange(
                    id=new_id,
                    key=key,
                    all_keys=[key],
                    text=text,
                    source_reviewers=[reviewer],
                    round_first_seen=round_num,
                    round_last_seen=round_num,
                    counter=1,
                )
                self.items[new_id] = new_item

    def get_eligible(self, current_round: int) -> List[PendingChange]:
        """
        Return items that meet eligibility criteria:
        - counter >= N (min_counter)
        - round_gap <= M (max_round_gap)
        Sorted by counter desc, then round_first_seen asc.
        Limited to top-K (max_per_round).
        """
        eligible = []
        for item in self.items.values():
            if item.accepted:
                continue
            round_gap = item.round_last_seen - item.round_first_seen
            if item.counter >= self.min_counter and round_gap <= self.max_round_gap:
                eligible.append(item)

        # Sort: higher counter first, then older first-seen
        eligible.sort(key=lambda x: (-x.counter, x.round_first_seen))
        return eligible[:self.max_per_round]

    def mark_accepted(self, item_ids: List[str], round_num: int, block_assignments: Dict[str, str]):
        """
        Mark items as accepted and move to history.

        Args:
            item_ids: List of pending item IDs to accept
            round_num: Current round number
            block_assignments: Mapping of item_id -> target SOUL block
        """
        for item_id in item_ids:
            if item_id not in self.items:
                continue
            item = self.items[item_id]
            if item.accepted:
                continue

            # Create archive record
            record = AcceptedRecord(
                id=item.id,
                key=item.key,
                all_keys=item.all_keys,
                text=item.text,
                source_reviewers=item.source_reviewers,
                round_first_seen=item.round_first_seen,
                round_last_seen=item.round_last_seen,
                counter=item.counter,
                accepted_round=round_num,
                block=block_assignments.get(item_id, "Decision Heuristics"),
            )
            self.accepted_history.append(record)

            # Remove from pending items (no longer in queue)
            del self.items[item_id]

    def get_accepted_history(self) -> List[AcceptedRecord]:
        """Return all accepted items with their history."""
        return self.accepted_history.copy()

    def get_pending_items(self) -> List[PendingChange]:
        """Return all non-accepted pending items."""
        return [item for item in self.items.values() if not item.accepted]

    def get_state(self) -> Dict:
        """Serialize queue state for checkpoint."""
        return {
            "items": {k: v.to_dict() for k, v in self.items.items()},
            "accepted_history": [r.to_dict() for r in self.accepted_history],
            "params": {
                "min_counter": self.min_counter,
                "max_round_gap": self.max_round_gap,
                "max_per_round": self.max_per_round,
            },
        }

    @classmethod
    def from_state(cls, state: Dict, cross_reviewer_mapping_path: Optional[str] = None) -> "SoulChangeQueue":
        """Restore queue from checkpoint."""
        queue = cls(
            min_counter=state["params"]["min_counter"],
            max_round_gap=state["params"]["max_round_gap"],
            max_per_round=state["params"]["max_per_round"],
            cross_reviewer_mapping_path=cross_reviewer_mapping_path,
        )
        for item_data in state["items"].values():
            item = PendingChange.from_dict(item_data)
            queue.items[item.id] = item
        for record_data in state.get("accepted_history", []):
            record = AcceptedRecord.from_dict(record_data)
            queue.accepted_history.append(record)
        return queue

    def save(self, path: Path):
        """Save queue to JSON file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.get_state(), f, ensure_ascii=False, indent=2)

    @classmethod
    def load(cls, path: Path, cross_reviewer_mapping_path: Optional[str] = None) -> "SoulChangeQueue":
        """Load queue from JSON file."""
        with open(path, "r", encoding="utf-8") as f:
            state = json.load(f)
        return cls.from_state(state, cross_reviewer_mapping_path=cross_reviewer_mapping_path)

    def __len__(self) -> int:
        return len(self.items)

    def __repr__(self) -> str:
        pending = len(self.get_pending_items())
        accepted = len(self.accepted_history)
        return f"SoulChangeQueue(pending={pending}, accepted={accepted}, N={self.min_counter}, M={self.max_round_gap}, K={self.max_per_round})"
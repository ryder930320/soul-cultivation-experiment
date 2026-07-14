#!/usr/bin/env python3
"""
Unit tests for SoulChangeQueue V6 - Checklist ID Matching Version

Tests (corresponding to Phase 2 acceptance criteria):
2.3 - Same reviewer, same item_index, 2 consecutive rounds -> triggers (counter=2, eligible)
2.4 - Item appears only once -> counter=1, NOT eligible
2.5 - Same item, round 1 and round 5 (gap=4 > M=2) -> NOT eligible even if counter=2
2.6 - Cross-reviewer mapping works: reviewer_a item_index=1 + reviewer_c item_index=2 (mapped) -> merged, counter=2
2.7 - Top-K limit: 3 eligible items, K=2 -> only 2 returned, 3rd stays in queue
2.8 - Accepted items removed from queue but preserved in history with round info
"""

import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.soul_queue import SoulChangeQueue, PendingChange, AcceptedRecord


def create_queue(**kwargs) -> SoulChangeQueue:
    """Create a queue with default V6 parameters and cross-reviewer mapping."""
    defaults = {
        "min_counter": 2,       # N=2
        "max_round_gap": 2,     # M=2
        "max_per_round": 2,     # K=2
        "cross_reviewer_mapping_path": str(
            Path(__file__).parent.parent / "config" / "cross_reviewer_mapping.json"
        ),
    }
    defaults.update(kwargs)
    return SoulChangeQueue(**defaults)


def add_suggestions(queue: SoulChangeQueue, round_num: int, *suggestions):
    """
    Helper to add suggestions in format:
    add_suggestions(queue, 1,
        ("reviewer_a", 1, "Prompt must require input validation"),
        ("reviewer_b", 2, "Prompt should require type hints"),
    )
    """
    suggestion_dicts = []
    reviewers = []
    for reviewer, item_index, text in suggestions:
        suggestion_dicts.append({"item_index": item_index, "suggestion": text})
        reviewers.append(reviewer)
    queue.add_suggestions(suggestion_dicts, reviewers, round_num)


def test_2_3_same_reviewer_two_consecutive_rounds():
    """
    2.3: Same reviewer, same item_index, 2 consecutive rounds -> triggers.
    Assert: counter becomes 2 and item is marked eligible.
    """
    print("=" * 60)
    print("Test 2.3: Same reviewer, same item_index, 2 consecutive rounds")
    print("=" * 60)

    queue = create_queue()

    # Round 1: reviewer_a proposes item_index=1
    add_suggestions(queue, 1,
        ("reviewer_a", 1, "Prompt must require input validation for all parameters"),
    )

    # Round 2: SAME reviewer_a proposes SAME item_index=1 (different wording)
    add_suggestions(queue, 2,
        ("reviewer_a", 1, "Prompt must require validating all input parameters"),
    )

    # Check eligible
    eligible = queue.get_eligible(current_round=2)

    print(f"Total items in queue: {len(queue.items)}")
    for item in queue.items.values():
        print(f"  [{item.counter}] key={item.key} text={item.text[:50]}...")
    print(f"Eligible items: {len(eligible)}")

    # Assertions
    assert len(queue.items) == 1, f"Expected 1 pending item, got {len(queue.items)}"
    item = list(queue.items.values())[0]
    assert item.counter == 2, f"Expected counter=2, got {item.counter}"
    assert item.key == ("reviewer_a", 1), f"Expected key=('reviewer_a', 1), got {item.key}"
    assert len(eligible) == 1, f"Expected 1 eligible, got {len(eligible)}"
    assert eligible[0].id == item.id, "Eligible item should be the same item"
    print("✅ PASS: Counter=2, item is eligible")
    return True


def test_2_4_single_appearance_not_eligible():
    """
    2.4: Item appears only once -> counter=1, NOT eligible.
    """
    print("\n" + "=" * 60)
    print("Test 2.4: Item appears only once")
    print("=" * 60)

    queue = create_queue()

    # Round 1 only
    add_suggestions(queue, 1,
        ("reviewer_a", 1, "Prompt must require input validation"),
        ("reviewer_b", 2, "Prompt should require type hints"),
    )

    # Round 2: Different items
    add_suggestions(queue, 2,
        ("reviewer_a", 3, "Prompt must require docstrings"),
        ("reviewer_b", 4, "Prompt should forbid eval/exec"),
    )

    eligible = queue.get_eligible(current_round=2)

    print(f"Total items in queue: {len(queue.items)}")
    for item in queue.items.values():
        print(f"  [{item.counter}] key={item.key} text={item.text[:50]}...")
    print(f"Eligible items: {len(eligible)}")

    # Assertions
    assert len(queue.items) == 4, f"Expected 4 pending items, got {len(queue.items)}"
    for item in queue.items.values():
        assert item.counter == 1, f"All items should have counter=1, got {item.counter}"
    assert len(eligible) == 0, f"Expected 0 eligible, got {len(eligible)}"
    print("✅ PASS: All items have counter=1, none eligible")
    return True


def test_2_5_gap_exceeds_M_not_eligible():
    """
    2.5: Same item in round 1 and round 5 (gap=4 > M=2) -> NOT eligible even if counter=2.
    """
    print("\n" + "=" * 60)
    print("Test 2.5: Gap exceeds M rounds (gap=4 > M=2)")
    print("=" * 60)

    queue = create_queue()

    # Round 1
    add_suggestions(queue, 1,
        ("reviewer_a", 1, "Prompt must require input validation"),
    )

    # Round 2: different item
    add_suggestions(queue, 2,
        ("reviewer_b", 2, "Prompt should require type hints"),
    )

    # Round 3: different item
    add_suggestions(queue, 3,
        ("reviewer_c", 3, "Prompt must forbid eval/exec"),
    )

    # Round 4: different item
    add_suggestions(queue, 4,
        ("reviewer_a", 4, "Prompt should require docstrings"),
    )

    # Round 5: SAME item_index=1 from reviewer_a (gap = 5-1 = 4 > M=2)
    add_suggestions(queue, 5,
        ("reviewer_a", 1, "Prompt must require validating all inputs"),
    )

    eligible = queue.get_eligible(current_round=5)

    print(f"Total items in queue: {len(queue.items)}")
    for item in queue.items.values():
        gap = item.round_last_seen - item.round_first_seen
        print(f"  [{item.counter}] key={item.key} rounds={item.round_first_seen}-{item.round_last_seen} gap={gap} text={item.text[:50]}...")
    print(f"Eligible items: {len(eligible)}")

    # Assertions
    # The item from round 1 and 5 should have counter=2 but gap=4 > M=2
    item = [i for i in queue.items.values() if i.key == ("reviewer_a", 1)][0]
    assert item.counter == 2, f"Expected counter=2, got {item.counter}"
    assert item.round_first_seen == 1, f"Expected first_seen=1, got {item.round_first_seen}"
    assert item.round_last_seen == 5, f"Expected last_seen=5, got {item.round_last_seen}"
    assert len(eligible) == 0, f"Expected 0 eligible (gap=4 > M=2), got {len(eligible)}"
    print("✅ PASS: Counter=2 but gap=4 > M=2, correctly NOT eligible")
    return True


def test_2_6_cross_reviewer_mapping_works():
    """
    2.6: Cross-reviewer mapping works.
    reviewer_a item_index=1 + reviewer_c item_index=2 (mapped in table) -> merged, counter=2.
    """
    print("\n" + "=" * 60)
    print("Test 2.6: Cross-reviewer mapping (reviewer_a:1 + reviewer_c:2)")
    print("=" * 60)

    queue = create_queue()

    # Round 1: reviewer_a item_index=1
    add_suggestions(queue, 1,
        ("reviewer_a", 1, "Prompt must require input validation for all parameters"),
    )

    # Round 2: reviewer_c item_index=2 (mapped to reviewer_a:1 in cross_reviewer_mapping.json)
    add_suggestions(queue, 2,
        ("reviewer_c", 2, "Prompt must require cleaning and checking external inputs"),
    )

    eligible = queue.get_eligible(current_round=2)

    print(f"Total items in queue: {len(queue.items)}")
    for item in queue.items.values():
        print(f"  [{item.counter}] keys={item.all_keys} text={item.text[:50]}...")
    print(f"Eligible items: {len(eligible)}")

    # Assertions
    assert len(queue.items) == 1, f"Expected 1 merged item, got {len(queue.items)}"
    item = list(queue.items.values())[0]
    assert item.counter == 2, f"Expected counter=2 (merged), got {item.counter}"
    # Should have both keys
    assert ("reviewer_a", 1) in item.all_keys, "Should contain reviewer_a:1"
    assert ("reviewer_c", 2) in item.all_keys, "Should contain reviewer_c:2"
    assert len(eligible) == 1, f"Expected 1 eligible, got {len(eligible)}"
    print("✅ PASS: Cross-reviewer items merged, counter=2, eligible")
    return True


def test_2_7_top_k_limit():
    """
    2.7: Top-K limit works.
    3 items reach eligibility threshold, K=2 -> only 2 returned, 3rd stays in queue.
    """
    print("\n" + "=" * 60)
    print("Test 2.7: Top-K limit (3 eligible, K=2)")
    print("=" * 60)

    queue = create_queue(max_per_round=2)  # K=2

    # We need 3 clusters that EACH get counter >= 2 within M=2 rounds.
    # Cluster 1: reviewer_a item 1 + reviewer_c item 2 (cross-mapped) -> counter=2
    add_suggestions(queue, 1, ("reviewer_a", 1, "Validation required"))
    add_suggestions(queue, 2, ("reviewer_c", 2, "Input cleaning required"))

    # Cluster 2: reviewer_b item 1 + reviewer_b item 1 (same reviewer, same item) -> counter=2
    add_suggestions(queue, 1, ("reviewer_b", 1, "Docstrings required"))
    add_suggestions(queue, 2, ("reviewer_b", 1, "Docstrings mandatory"))

    # Cluster 3: reviewer_a item 3 + reviewer_a item 3 (same reviewer, same item) -> counter=2
    add_suggestions(queue, 1, ("reviewer_a", 3, "Must specify return types"))
    add_suggestions(queue, 2, ("reviewer_a", 3, "Return types and exceptions required"))

    eligible = queue.get_eligible(current_round=2)

    print(f"Total items in queue: {len(queue.items)}")
    for item in queue.items.values():
        print(f"  [{item.counter}] keys={item.all_keys} text={item.text[:50]}...")
    print(f"Eligible items (K=2): {len(eligible)}")
    for item in eligible:
        print(f"  ✓ [{item.counter}] {item.text[:50]}...")

    # Should have 3 eligible clusters but only return top 2
    assert len(queue.items) == 3, f"Expected 3 pending clusters, got {len(queue.items)}"
    assert len(eligible) == 2, f"Expected 2 eligible (K=2), got {len(eligible)}"
    # The 3rd item should still be in queue (not accepted yet)
    assert len(queue.get_pending_items()) == 3, "All 3 should still be pending"
    print("✅ PASS: 3 eligible clusters, only top 2 returned, 3rd stays in queue")
    return True


def test_2_8_accepted_removed_from_queue_preserved_in_history():
    """
    2.8: Accepted item removed from queue but preserved in history with round info.
    """
    print("\n" + "=" * 60)
    print("Test 2.8: Accepted items removed from queue, preserved in history")
    print("=" * 60)

    queue = create_queue()

    # Round 1 & 2: Create eligible item
    add_suggestions(queue, 1, ("reviewer_a", 1, "Prompt must require input validation"))
    add_suggestions(queue, 2, ("reviewer_a", 1, "Prompt must require validating all inputs"))

    eligible = queue.get_eligible(current_round=2)
    assert len(eligible) == 1
    item_id = eligible[0].id
    print(f"Item to accept: {item_id}, text: {eligible[0].text[:50]}...")

    # Mark as accepted in round 2
    queue.mark_accepted([item_id], round_num=2, block_assignments={item_id: "Decision Heuristics"})

    # Check queue
    pending = queue.get_pending_items()
    history = queue.get_accepted_history()

    print(f"Pending items in queue: {len(pending)}")
    print(f"Accepted history records: {len(history)}")

    if history:
        rec = history[0]
        print(f"  History record: id={rec.id}, accepted_round={rec.accepted_round}, block={rec.block}, keys={rec.all_keys}")

    # Assertions
    assert len(pending) == 0, f"Expected 0 pending items after acceptance, got {len(pending)}"
    assert len(history) == 1, f"Expected 1 history record, got {len(history)}"

    rec = history[0]
    assert rec.accepted_round == 2, f"Expected accepted_round=2, got {rec.accepted_round}"
    assert rec.block == "Decision Heuristics", f"Expected block='Decision Heuristics', got {rec.block}"
    assert rec.counter == 2, f"Expected counter=2 in history, got {rec.counter}"
    assert ("reviewer_a", 1) in rec.all_keys, "History should preserve all keys"

    # Item should NOT be in items dict anymore
    assert item_id not in queue.items, "Accepted item should be removed from items dict"
    print("✅ PASS: Item removed from queue, preserved in history with round info")
    return True


def test_additional_checkpoint_save_load():
    """Test that queue state can be saved and loaded (checkpoint/resume)."""
    print("\n" + "=" * 60)
    print("Test: Checkpoint save/load")
    print("=" * 60)

    import tempfile

    queue = create_queue()
    add_suggestions(queue, 1, ("reviewer_a", 1, "Validation required"))
    add_suggestions(queue, 2, ("reviewer_c", 2, "Input cleaning required"))  # cross-mapped
    # Mark one as accepted
    eligible = queue.get_eligible(current_round=2)
    if eligible:
        queue.mark_accepted([eligible[0].id], round_num=2, block_assignments={eligible[0].id: "Red Lines"})

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
        temp_path = Path(f.name)

    try:
        queue.save(temp_path)
        loaded = SoulChangeQueue.load(
            temp_path,
            cross_reviewer_mapping_path=str(
                Path(__file__).parent.parent / "config" / "cross_reviewer_mapping.json"
            ),
        )

        assert len(loaded.items) == len(queue.items), "Items count mismatch after load"
        assert len(loaded.accepted_history) == len(queue.accepted_history), "History count mismatch"
        assert loaded.min_counter == queue.min_counter
        assert loaded.max_round_gap == queue.max_round_gap
        assert loaded.max_per_round == queue.max_per_round

        # Verify cross-reviewer mapping loaded
        assert ("reviewer_a", 1) in loaded._equivalence_map or ("reviewer_c", 2) in loaded._equivalence_map
        print("✅ PASS: Checkpoint save/load works")
        return True
    finally:
        if temp_path.exists():
            temp_path.unlink()


def run_all_tests():
    """Run all unit tests."""
    print("\n" + "=" * 60)
    print("SOUL Change Queue V6 - Unit Tests")
    print("Checklist ID Matching + Cross-Reviewer Mapping")
    print("=" * 60)

    results = []
    results.append(("2.3 Same reviewer, 2 consecutive rounds", test_2_3_same_reviewer_two_consecutive_rounds()))
    results.append(("2.4 Single appearance", test_2_4_single_appearance_not_eligible()))
    results.append(("2.5 Gap exceeds M", test_2_5_gap_exceeds_M_not_eligible()))
    results.append(("2.6 Cross-reviewer mapping", test_2_6_cross_reviewer_mapping_works()))
    results.append(("2.7 Top-K limit", test_2_7_top_k_limit()))
    results.append(("2.8 Accepted removed from queue, kept in history", test_2_8_accepted_removed_from_queue_preserved_in_history()))
    results.append(("Checkpoint save/load", test_additional_checkpoint_save_load()))

    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)
    all_pass = True
    for name, result in results:
        status = "✅ PASS" if result else "❌ FAIL"
        print(f"  {status}: {name}")
        if not result:
            all_pass = False

    if all_pass:
        print("\n🎉 ALL TESTS PASSED!")
    else:
        print("\n❌ SOME TESTS FAILED")

    return all_pass


if __name__ == "__main__":
    import sys
    sys.exit(0 if run_all_tests() else 1)
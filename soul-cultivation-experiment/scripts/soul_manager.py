#!/usr/bin/env python3
"""
SOUL Manager - Phase 5: SOUL.md 修改流程與人工核准

Implements:
5.1 diff 產出但不自動套用 - generates diff file, pauses for manual approval
5.2 每筆新增條目都附來源與理由 - enforces format: {block, content, source_reviewers, round_added, rationale}
5.3 備份機制存在 - creates timestamped backup before each modification
"""

import json
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional, Any
from datetime import datetime


@dataclass
class SoulEntry:
    """A single entry in SOUL.md with full metadata (per Section 2.3 of design doc)."""
    block: str                    # "Core Principles" | "Decision Heuristics" | "Red Lines" | "Style Preferences"
    content: str                  # The actual text content
    source_reviewers: List[str]   # e.g., ["reviewer_a", "reviewer_c"]
    round_added: int              # Round number when added
    rationale: str                # Why this change was made
    entry_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    added_at: float = field(default_factory=time.time)
    
    def to_dict(self) -> Dict:
        return asdict(self)
    
    @classmethod
    def from_dict(cls, data: Dict) -> "SoulEntry":
        return cls(**data)
    
    def to_markdown_line(self) -> str:
        """Format as markdown list item with metadata comment."""
        meta = f"  <!-- source: {','.join(self.source_reviewers)} | round: {self.round_added} | rationale: {self.rationale} | id: {self.entry_id} -->"
        return f"- {self.content}{meta}"


class SoulManager:
    """
    Manages SOUL.md with diff generation, manual approval, and backup mechanism.
    """
    
    VALID_BLOCKS = [
        "Core Principles",
        "Decision Heuristics", 
        "Red Lines",
        "Style Preferences"
    ]
    
    def __init__(self, soul_path: Path, backup_dir: Optional[Path] = None, diff_dir: Optional[Path] = None):
        self.soul_path = Path(soul_path)
        self.backup_dir = backup_dir or (self.soul_path.parent / "backups" / "soul")
        self.diff_dir = diff_dir or (self.soul_path.parent / "diffs" / "soul")
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.diff_dir.mkdir(parents=True, exist_ok=True)
    
    def read_soul(self) -> str:
        """Read current SOUL.md content."""
        return self.soul_path.read_text(encoding="utf-8")
    
    def write_soul(self, content: str):
        """Write SOUL.md content."""
        self.soul_path.write_text(content, encoding="utf-8")
    
    def _create_backup(self, round_num: int) -> Path:
        """Create timestamped backup of current SOUL.md."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_name = f"SOUL_round{round_num:02d}_{timestamp}.md"
        backup_path = self.backup_dir / backup_name
        backup_path.write_text(self.read_soul(), encoding="utf-8")
        return backup_path
    
    def _generate_diff(self, old_content: str, new_content: str, round_num: int) -> Path:
        """Generate unified diff between old and new SOUL content."""
        import difflib
        
        old_lines = old_content.splitlines(keepends=True)
        new_lines = new_content.splitlines(keepends=True)
        
        diff = difflib.unified_diff(
            old_lines, new_lines,
            fromfile=f"SOUL.md (round {round_num-1})",
            tofile=f"SOUL.md (round {round_num})",
            lineterm=""
        )
        
        diff_text = "".join(diff)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        diff_name = f"SOUL_diff_round{round_num:02d}_{timestamp}.patch"
        diff_path = self.diff_dir / diff_name
        diff_path.write_text(diff_text, encoding="utf-8")
        return diff_path
    
    def _parse_soul_entries(self, content: str) -> List[SoulEntry]:
        """Parse SOUL.md and extract structured entries."""
        entries = []
        current_block = None
        lines = content.splitlines()
        
        for i, line in enumerate(lines):
            stripped = line.strip()
            # Detect block headers
            if stripped.startswith("## "):
                block_name = stripped[3:].strip()
                if block_name in self.VALID_BLOCKS:
                    current_block = block_name
                continue
            
            # Parse list items with metadata comments
            if stripped.startswith("- ") and current_block:
                content_part = stripped[2:]
                meta = {}
                
                # Extract metadata from HTML comment
                if "<!--" in content_part and "-->" in content_part:
                    start = content_part.index("<!--") + 4
                    end = content_part.index("-->")
                    meta_str = content_part[start:end].strip()
                    content_part = content_part[:start-5].strip()
                    
                    # Parse metadata
                    for part in meta_str.split("|"):
                        part = part.strip()
                        if part.startswith("source:"):
                            meta["source_reviewers"] = [s.strip() for s in part[7:].split(",")]
                        elif part.startswith("round:"):
                            meta["round_added"] = int(part[6:].strip())
                        elif part.startswith("rationale:"):
                            meta["rationale"] = part[10:].strip()
                        elif part.startswith("id:"):
                            meta["entry_id"] = part[3:].strip()
                
                entries.append(SoulEntry(
                    block=current_block,
                    content=content_part,
                    source_reviewers=meta.get("source_reviewers", []),
                    round_added=meta.get("round_added", 0),
                    rationale=meta.get("rationale", ""),
                    entry_id=meta.get("entry_id", uuid.uuid4().hex[:8])
                ))
        
        return entries
    
    def validate_entries(self, entries: List[Dict]) -> List[str]:
        """Validate that all entries have required fields per Section 2.3."""
        errors = []
        required_fields = ["block", "content", "source_reviewers", "round_added", "rationale"]
        
        for i, entry in enumerate(entries):
            for field in required_fields:
                if field not in entry:
                    errors.append(f"Entry {i}: missing required field '{field}'")
                    continue
                
                if field == "block" and entry[field] not in self.VALID_BLOCKS:
                    errors.append(f"Entry {i}: invalid block '{entry[field]}', must be one of {self.VALID_BLOCKS}")
                
                if field == "source_reviewers" and not isinstance(entry[field], list):
                    errors.append(f"Entry {i}: source_reviewers must be a list")
                
                if field == "round_added" and not isinstance(entry[field], int):
                    errors.append(f"Entry {i}: round_added must be an integer")
        
        return errors
    
    def apply_changes_with_approval(
        self,
        current_soul: str,
        changes: List[Dict],
        round_num: int,
        auto_approve: bool = False
    ) -> Dict[str, Any]:
        """
        Apply SOUL changes with diff generation and manual approval.
        
        Args:
            current_soul: Current SOUL.md content
            changes: List of change dicts with keys: block, content, source_reviewers, rationale
            round_num: Current round number
            auto_approve: If True, skip manual approval (for testing)
        
        Returns:
            Dict with keys: success, new_soul, diff_path, backup_path, requires_approval, approval_file, applied_changes
        """
        # Validate entries
        errors = self.validate_entries(changes)
        if errors:
            return {
                "success": False,
                "error": "Validation failed: " + "; ".join(errors),
                "new_soul": current_soul,
                "diff_path": None,
                "backup_path": None,
                "applied_changes": []
            }
        
        # Build new SOUL content
        new_soul = self._build_new_soul(current_soul, changes, round_num)
        
        # Generate diff
        diff_path = self._generate_diff(current_soul, new_soul, round_num)
        
        # Create backup BEFORE applying
        backup_path = self._create_backup(round_num)
        
        # If not auto-approve, save diff and wait for manual approval
        if not auto_approve:
            approval_file = self.diff_dir / f"PENDING_APPROVAL_round{round_num:02d}.json"
            approval_data = {
                "round": round_num,
                "diff_path": str(diff_path),
                "backup_path": str(backup_path),
                "changes": changes,
                "status": "pending",
                "created_at": datetime.now().isoformat()
            }
            approval_file.write_text(json.dumps(approval_data, ensure_ascii=False, indent=2))
            
            return {
                "success": True,
                "requires_approval": True,
                "new_soul": new_soul,
                "diff_path": str(diff_path),
                "backup_path": str(backup_path),
                "approval_file": str(approval_file),
                "message": f"Diff generated at {diff_path}. Run apply_soul_changes.py --approve {round_num} to apply."
            }
        
        # Auto-apply (for testing or after approval)
        self.write_soul(new_soul)
        
        return {
            "success": True,
            "requires_approval": False,
            "new_soul": new_soul,
            "diff_path": str(diff_path),
            "backup_path": str(backup_path),
            "applied_changes": changes
        }
    
    def _build_new_soul(self, current_soul: str, changes: List[Dict], round_num: int) -> str:
        """Build new SOUL content by appending changes to appropriate blocks."""
        lines = current_soul.splitlines()
        
        # Group changes by block
        changes_by_block: Dict[str, List[Dict]] = {}
        for ch in changes:
            block = ch["block"]
            if block not in changes_by_block:
                changes_by_block[block] = []
            changes_by_block[block].append(ch)
        
        # Insert each change after its block header
        for block, block_changes in changes_by_block.items():
            # Match block header with or without Chinese text in parentheses
            for i, line in enumerate(lines):
                if line.strip().startswith(f"## {block}"):
                    # Insert after the header, before next header or end
                    insert_idx = i + 1
                    # Find next header
                    for j in range(i + 1, len(lines)):
                        if lines[j].strip().startswith("## "):
                            insert_idx = j
                            break
                    
                    # Build entry lines
                    for ch in block_changes:
                        entry = SoulEntry(
                            block=block,
                            content=ch["content"],
                            source_reviewers=ch["source_reviewers"],
                            round_added=ch.get("round_added", round_num),
                            rationale=ch["rationale"]
                        )
                        lines.insert(insert_idx, entry.to_markdown_line())
                        insert_idx += 1
                    break
        
        return "\n".join(lines)
    
    def approve_and_apply(self, round_num: int) -> Dict[str, Any]:
        """Approve pending changes for a round and apply them."""
        approval_file = self.diff_dir / f"PENDING_APPROVAL_round{round_num:02d}.json"
        
        if not approval_file.exists():
            return {
                "success": False,
                "error": f"No pending approval for round {round_num}"
            }
        
        approval_data = json.loads(approval_file.read_text(encoding="utf-8"))
        
        if approval_data["status"] != "pending":
            return {
                "success": False,
                "error": f"Approval status is {approval_data['status']}, not pending"
            }
        
        # Read current SOUL (might have changed since diff was generated)
        current_soul = self.read_soul()
        
        # Apply changes
        result = self.apply_changes_with_approval(
            current_soul=current_soul,
            changes=approval_data["changes"],
            round_num=round_num,
            auto_approve=True
        )
        
        # Update approval status
        approval_data["status"] = "approved"
        approval_data["approved_at"] = datetime.now().isoformat()
        approval_data["applied"] = True
        approval_file.write_text(json.dumps(approval_data, ensure_ascii=False, indent=2))
        
        return result
    
    def reject_changes(self, round_num: int) -> Dict[str, Any]:
        """Reject pending changes for a round."""
        approval_file = self.diff_dir / f"PENDING_APPROVAL_round{round_num:02d}.json"
        
        if not approval_file.exists():
            return {
                "success": False,
                "error": f"No pending approval for round {round_num}"
            }
        
        approval_data = json.loads(approval_file.read_text(encoding="utf-8"))
        approval_data["status"] = "rejected"
        approval_data["rejected_at"] = datetime.now().isoformat()
        approval_file.write_text(json.dumps(approval_data, ensure_ascii=False, indent=2))
        
        return {
            "success": True,
            "message": f"Changes for round {round_num} rejected"
        }
    
    def list_backups(self) -> List[Dict[str, Any]]:
        """List all SOUL backups with metadata."""
        backups = []
        for f in sorted(self.backup_dir.glob("SOUL_round*.md")):
            name = f.stem
            parts = name.split("_")
            round_num = int(parts[1].replace("round", ""))
            timestamp = "_".join(parts[2:])
            stat = f.stat()
            backups.append({
                "file": str(f),
                "round": round_num,
                "timestamp": timestamp,
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat()
            })
        return backups
    
    def list_diffs(self) -> List[Dict[str, Any]]:
        """List all generated diffs."""
        diffs = []
        for f in sorted(self.diff_dir.glob("SOUL_diff_round*.patch")):
            name = f.stem
            parts = name.split("_")
            round_num = int(parts[2].replace("round", ""))
            timestamp = "_".join(parts[3:])
            stat = f.stat()
            diffs.append({
                "file": str(f),
                "round": round_num,
                "timestamp": timestamp,
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat()
            })
        return diffs
    
    def get_pending_approvals(self) -> List[Dict[str, Any]]:
        """List all pending approvals."""
        pending = []
        for f in sorted(self.diff_dir.glob("PENDING_APPROVAL_round*.json")):
            data = json.loads(f.read_text(encoding="utf-8"))
            pending.append(data)
        return pending


def main():
    """CLI for manual approval workflow."""
    import argparse
    
    parser = argparse.ArgumentParser(description="SOUL.md change approval tool")
    parser.add_argument("--approve", type=int, help="Approve and apply changes for round N")
    parser.add_argument("--reject", type=int, help="Reject pending changes for round N")
    parser.add_argument("--list-backups", action="store_true", help="List all backups")
    parser.add_argument("--list-diffs", action="store_true", help="List all diffs")
    parser.add_argument("--list-pending", action="store_true", help="List pending approvals")
    parser.add_argument("--soul-path", type=Path, default=Path(__file__).parent.parent / "config" / "SOUL_MAIN_EDITOR.md")
    
    args = parser.parse_args()
    
    manager = SoulManager(args.soul_path)
    
    if args.list_backups:
        for b in manager.list_backups():
            print(f"Round {b['round']:2d} | {b['timestamp']} | {b['size']} bytes | {b['file']}")
        return
    
    if args.list_diffs:
        for d in manager.list_diffs():
            print(f"Round {d['round']:2d} | {d['timestamp']} | {d['size']} bytes | {d['file']}")
        return
    
    if args.list_pending:
        for p in manager.get_pending_approvals():
            print(f"Round {p['round']} | {p['created_at']} | {len(p['changes'])} changes | {p['status']}")
        return
    
    if args.approve:
        result = manager.approve_and_apply(args.approve)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    
    if args.reject:
        result = manager.reject_changes(args.reject)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    
    parser.print_help()


if __name__ == "__main__":
    main()
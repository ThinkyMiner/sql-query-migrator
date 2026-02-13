"""
Checkpoint manager — saves and loads intermediate results so you can:
1. Resume from any stage if something fails
2. Inspect what each stage produced
3. Re-run individual stages with tweaked prompts
"""

import json
import os
from datetime import datetime
from pathlib import Path


class CheckpointManager:
    def __init__(self, output_dir: str = "./checkpoints"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.stages = [
            "1_parse",
            "2_understand",
            "3_detect",
            "4_translate",
            "5_validate",
        ]
        self.status_file = self.output_dir / "status.json"
        self._load_status()

    def _load_status(self):
        if self.status_file.exists():
            with open(self.status_file) as f:
                self.status = json.load(f)
        else:
            self.status = {
                "current_stage": None,
                "completed_stages": [],
                "started_at": datetime.now().isoformat(),
                "last_updated": None,
            }

    def _save_status(self):
        self.status["last_updated"] = datetime.now().isoformat()
        with open(self.status_file, "w") as f:
            json.dump(self.status, f, indent=2)

    def save_checkpoint(self, stage: str, data: dict, metadata: dict = None):
        """Save a stage's output."""
        checkpoint = {
            "stage": stage,
            "timestamp": datetime.now().isoformat(),
            "data": data,
            "metadata": metadata or {},
        }
        filepath = self.output_dir / f"{stage}.json"
        with open(filepath, "w") as f:
            json.dump(checkpoint, f, indent=2, default=str)

        if stage not in self.status["completed_stages"]:
            self.status["completed_stages"].append(stage)
        self.status["current_stage"] = stage
        self._save_status()
        print(f"  ✓ Checkpoint saved: {stage}")

    def load_checkpoint(self, stage: str) -> dict | None:
        """Load a stage's output."""
        filepath = self.output_dir / f"{stage}.json"
        if filepath.exists():
            with open(filepath) as f:
                return json.load(f)
        return None

    def get_last_completed_stage(self) -> str | None:
        """Get the last completed stage name."""
        if self.status["completed_stages"]:
            return self.status["completed_stages"][-1]
        return None

    def should_skip(self, stage: str) -> bool:
        """Check if a stage was already completed (for resume)."""
        return stage in self.status["completed_stages"]

    def reset(self):
        """Clear all checkpoints."""
        for f in self.output_dir.glob("*.json"):
            f.unlink()
        self._load_status()
        print("  ✓ All checkpoints cleared")

    def show_progress(self):
        """Print current progress."""
        print("\n" + "=" * 50)
        print("PIPELINE PROGRESS")
        print("=" * 50)
        for stage in self.stages:
            status = "✅" if stage in self.status["completed_stages"] else "⬜"
            print(f"  {status} {stage}")
        print("=" * 50 + "\n")
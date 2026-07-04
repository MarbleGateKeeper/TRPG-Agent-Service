import json
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


@dataclass
class StageJsonValidationBridge:
    validation_bridge: object
    work_dir: Path

    def validate_json_payload(self, payload: dict, schema: str) -> dict:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        draft_path = self.work_dir / f"stage-draft-{uuid4().hex}.json"
        draft_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        result = self.validation_bridge.validate(draft_path, schema=schema)
        return {
            "ok": bool(result.ok),
            "schema": schema,
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "command": list(result.command),
        }

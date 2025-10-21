import os
from typing import Any, Dict, Optional

from app.gmail_advisor_agent import GmailAdvisorAgent


class StorageAgent:
    """Aggregates storage hygiene across services (currently Gmail only).

    Produces a concise plan and can optionally apply safe actions.
    """

    def __init__(self, composio_api_key: Optional[str], user_id: Optional[str] = None):
        self.api_key = composio_api_key
        self.user_id = user_id or os.getenv("COMPOSIO_USER_ID", "pg-test-f4aae520-9c06-4be2-80e9-8f61c64a0a09")
        self.gmail = GmailAdvisorAgent(self.api_key, user_id=self.user_id)

    def summarize_and_optionally_apply(
        self,
        auto_apply: bool = False,
        promotions_days: int = 90,
        min_size_mb: int = 10,
        limit: int = 500,
    ) -> Dict[str, Any]:
        """Return a consolidated plan across services and optionally apply safe actions."""
        if not self.api_key:
            return {"error": "COMPOSIO_API_KEY not configured"}

        # Gmail
        g = self.gmail.analyze(promotions_days=promotions_days, min_size_mb=min_size_mb, limit=limit)
        gmail_suggest = self.gmail.suggest(g["promotions"], g["large"])
        applied: Dict[str, int] = {}
        if auto_apply:
            applied = self.gmail.apply(g["promotions"], g["large"])

        summary_lines = []
        for s in gmail_suggest["summary"]:
            summary_lines.append(f"Gmail: {s}")
        if not summary_lines:
            summary_lines.append("Gmail: No significant actions suggested")

        plan: Dict[str, Any] = {
            "summary": summary_lines,
            "details": {"gmail": gmail_suggest},
        }
        if auto_apply:
            plan["applied"] = {"gmail": applied}
        return plan
import os
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime, timezone

try:
    import google.generativeai as genai
except Exception:
    genai = None

INVENTORY_PATHS = [
    "drive_inventory.json",
    os.path.join(os.getcwd(), "drive_inventory.json"),
]
DUPLICATES_PATHS = [
    "drive_duplicates.json",
    os.path.join(os.getcwd(), "drive_duplicates.json"),
]


@dataclass
class FileItem:
    id: str
    name: str
    mimeType: Optional[str]
    size: Optional[int]
    createdTime: Optional[str]
    modifiedTime: Optional[str]
    parents: List[str]

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "FileItem":
        return FileItem(
            id=str(d.get("id")),
            name=d.get("name") or "",
            mimeType=d.get("mimeType"),
            size=int(d.get("size")) if d.get("size") not in (None, "") else None,
            createdTime=d.get("createdTime"),
            modifiedTime=d.get("modifiedTime"),
            parents=list(d.get("parents", [])),
        )


def _load_json(candidates: List[str]) -> Optional[Dict[str, Any]]:
    for p in candidates:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as fh:
                    return json.load(fh)
            except Exception:
                continue
    return None


def _human_bytes(n: int) -> str:
    if n is None:
        return "0 B"
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024 or unit == "TB":
            return f"{n:.2f} {unit}" if unit != "B" else f"{n} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        if ts.endswith("Z"):
            ts = ts[:-1] + "+00:00"
        return datetime.fromisoformat(ts)
    except Exception:
        return None


class StorageAdvisorAgent:
    def __init__(self, gemini_api_key: Optional[str] = None):
        self.gemini_api_key = gemini_api_key
        self.model = None
        if gemini_api_key and genai:
            try:
                genai.configure(api_key=gemini_api_key)
                self.model = genai.GenerativeModel(
                    model_name="gemini-2.0-flash-exp",
                    system_instruction=(
                        "You concisely summarize storage optimization recommendations. "
                        "Prefer short bullet points with estimated savings."
                    ),
                )
            except Exception:
                self.model = None

    def load_reports(self) -> Tuple[List[FileItem], Dict[str, List[Dict[str, Any]]]]:
        inv = _load_json(INVENTORY_PATHS) or {"files": [], "folders": []}
        dup = _load_json(DUPLICATES_PATHS) or {"duplicateGroups": {}}
        files = [FileItem.from_dict(f) for f in inv.get("files", [])]
        dup_groups = dup.get("duplicateGroups", {})
        return files, dup_groups

    def analyze(self, files: List[FileItem], dup_groups: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
        total_size = sum(f.size or 0 for f in files)
        large_threshold = max(100 * 1024 * 1024, int(0.01 * total_size))
        now = datetime.now(timezone.utc)
        stale_cutoff_days = 365

        largest = sorted(files, key=lambda f: (f.size or 0), reverse=True)[:20]

        stale: List[FileItem] = []
        for f in files:
            mt = _parse_iso(f.modifiedTime)
            if mt and (now - mt).days >= stale_cutoff_days:
                stale.append(f)
        stale = sorted(stale, key=lambda f: (f.size or 0), reverse=True)[:50]

        dup_count = len(dup_groups or {})
        dup_space = 0
        for group in (dup_groups or {}).values():
            sizes = sorted([(g.get("size") or 0) for g in group], reverse=True)
            dup_space += sum(sizes[1:])

        to_zip = [f for f in files if (f.size or 0) >= large_threshold and (not f.mimeType or not f.mimeType.startswith("application/vnd.google-apps"))]
        to_zip = sorted(to_zip, key=lambda f: (f.size or 0), reverse=True)[:20]

        return {
            "totals": {
                "files": len(files),
                "sizeBytes": total_size,
                "sizeHuman": _human_bytes(total_size),
                "duplicateGroups": dup_count,
                "duplicateSpaceBytes": dup_space,
                "duplicateSpaceHuman": _human_bytes(dup_space),
            },
            "largest": [f.__dict__ for f in largest],
            "stale": [f.__dict__ for f in stale],
            "zipCandidates": [f.__dict__ for f in to_zip],
        }

    def suggest(self, analysis: Dict[str, Any]) -> str:
        t = analysis["totals"]
        bullets = []
        if t.get("duplicateGroups", 0) > 0:
            bullets.append(
                f"Delete duplicates: {t['duplicateGroups']} groups → reclaim ~{t['duplicateSpaceHuman']}."
            )
        if analysis.get("zipCandidates"):
            top = analysis["zipCandidates"][0]
            bullets.append(
                f"Compress large files (e.g., '{top['name']}' {_human_bytes(top.get('size') or 0)}) into zip archives to reduce space."
            )
        if analysis.get("stale"):
            s = analysis["stale"][0]
            bullets.append(
                f"Archive stale files not modified in 12+ months (e.g., '{s['name']}')."
            )
        if not bullets:
            bullets.append("No immediate actions needed. Storage looks healthy.")

        text = "\n".join([f"- {b}" for b in bullets])
        return text

    def suggest_with_llm(self, analysis: Dict[str, Any]) -> str:
        deterministic = self.suggest(analysis)
        if not self.model:
            return deterministic
        prompt = (
            "Rewrite the following storage optimization suggestions as concise, actionable bullets (<=5 bullets).\n\n"
            f"Context (JSON):\n{json.dumps(analysis['totals'], indent=2)}\n\n"
            f"Draft bullets:\n{deterministic}\n\n"
            "Prefer direct phrasing like 'Delete duplicates', 'Compress large files', 'Archive stale media'."
        )
        try:
            resp = self.model.generate_content(prompt)
            return resp.text.strip() if getattr(resp, "text", None) else deterministic
        except Exception:
            return deterministic


def run_cli():
    api_key = os.getenv("GEMINI_API_KEY")
    agent = StorageAdvisorAgent(api_key)
    files, dup_groups = agent.load_reports()
    if not files:
        print("⚠️ drive_inventory.json not found or empty. Run `python app/drive.py` first.")
        return

    analysis = agent.analyze(files, dup_groups)
    print("\n📊 Storage overview:")
    print(json.dumps(analysis["totals"], indent=2))

    print("\n✅ Suggested actions:")
    suggestions = agent.suggest_with_llm(analysis)
    print(suggestions)

    plan = {
        "generatedAt": datetime.utcnow().isoformat() + "Z",
        "suggestions": suggestions,
        "topLargest": analysis.get("largest", [])[:10],
        "duplicateGroups": len(dup_groups or {}),
        "estimatedSavingsBytes": analysis["totals"].get("duplicateSpaceBytes", 0),
    }
    with open("storage_advisor_plan.json", "w", encoding="utf-8") as fh:
        json.dump(plan, fh, indent=2)
    print("\n💾 Saved plan to storage_advisor_plan.json")


if __name__ == "__main__":
    run_cli()

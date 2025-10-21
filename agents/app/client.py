import os
import json
from typing import Any, Dict

from app.gmail_advisor_agent import GmailAdvisorAgent
from app import drive


def run_client() -> int:
    print("\n=== Storage Hygiene Client ===\n")

    api_key = os.getenv("COMPOSIO_API_KEY")
    if not api_key:
        print("COMPOSIO_API_KEY is not set. Please set it and re-run.")
        return 2
    user_id = os.getenv("COMPOSIO_USER_ID", "pg-test-f4aae520-9c06-4be2-80e9-8f61c64a0a09")

    print("Choose a platform:")
    print("  1) Google Drive")
    print("  2) Gmail")
    choice = input("Enter 1 or 2: ").strip()

    if choice == "1":
        print("\nPlatform: Google Drive\n")
        try:
            drive.ensure_connection()
        except Exception as e:
            print(f"Drive connection failed: {e}")
            return 1

        plan = drive.build_drive_plan()
        print("\nSuggested actions:\n" + "\n".join(plan.get("summary", [])))
        confirm = input("\nApply these actions? (y/N): ").strip().lower()
        if confirm == "y":
            applied = drive.apply_drive_plan(plan, move_to_trash=True)
            print("\nApplied:")
            print(json.dumps(applied, indent=2))
        else:
            print("\nNo changes applied.")
        return 0

    elif choice == "2":
        print("\nPlatform: Gmail\n")
        ga = GmailAdvisorAgent(composio_api_key=api_key, user_id=user_id)
        try:
            ga.ensure_connection()
        except Exception as e:
            print(f"Gmail connection failed: {e}")
            return 1

        promotions_days = int(input("Archive promotions older than N days (default 90): ") or "90")
        min_size_mb = int(input("Treat emails larger than N MB as large (default 10): ") or "10")
        limit = int(input("Scan up to N messages for duplicates (default 500): ") or "500")

        base = ga.analyze(promotions_days=promotions_days, min_size_mb=min_size_mb, limit=limit)
        dups = ga.find_duplicates(limit=limit)
        dup_ids = dups.get("delete_ids", [])

        summary = []
        if base.get("promotions"):
            summary.append(f"Archive {len(base['promotions'])} old promotions")
        if base.get("large"):
            summary.append(f"Archive {len(base['large'])} large emails")
        if dup_ids:
            summary.append(f"Delete {len(dup_ids)} duplicate emails (keep newest)")
        if not summary:
            summary.append("No significant actions suggested")

        print("\nSuggested actions:\n" + "\n".join(f"- {s}" for s in summary))
        confirm = input("\nApply these actions? (y/N): ").strip().lower()
        if confirm == "y":
            applied = ga.apply(base.get("promotions", []), base.get("large", []), duplicate_ids=dup_ids, hard_delete_duplicates=False)
            print("\nApplied:")
            print(json.dumps(applied, indent=2))
        else:
            print("\nNo changes applied.")
        return 0

    else:
        print("Invalid selection.")
        return 2

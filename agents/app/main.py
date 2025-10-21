import argparse
import os
import json
from typing import Any, Dict
from dotenv import load_dotenv
from app.gmail_advisor_agent import GmailAdvisorAgent
from app.storage_agent import StorageAgent
from app.client import run_client

load_dotenv()

def cmd_gmail(args: argparse.Namespace) -> int:
    api_key = os.getenv("COMPOSIO_API_KEY")
    if not api_key:
        print("Error: COMPOSIO_API_KEY is not set.")
        return 2

    advisor = GmailAdvisorAgent(composio_api_key=api_key, user_id=os.getenv("COMPOSIO_USER_ID"))
    results = advisor.analyze(
        promotions_days=args.promotions_days,
        min_size_mb=args.min_size_mb,
        limit=args.limit,
    )
    duplicate_ids = []
    if args.duplicates:
        dup = advisor.find_duplicates(limit=args.limit)
        duplicate_ids = dup.get("delete_ids", [])
    suggested = advisor.suggest(results["promotions"], results["large"])
    if args.apply:
        applied = advisor.apply(results["promotions"], results["large"], duplicate_ids=duplicate_ids, hard_delete_duplicates=args.hard_delete)
        suggested["applied"] = applied
    print(json.dumps(suggested, indent=2))
    return 0


def cmd_storage(args: argparse.Namespace) -> int:
    api_key = os.getenv("COMPOSIO_API_KEY")
    if not api_key:
        print("Error: COMPOSIO_API_KEY is not set.")
        return 2
    agent = StorageAgent(api_key, user_id=os.getenv("COMPOSIO_USER_ID"))
    plan: Dict[str, Any] = agent.summarize_and_optionally_apply(
        auto_apply=args.apply,
        promotions_days=args.promotions_days,
        min_size_mb=args.min_size_mb,
        limit=args.limit,
    )
    print(json.dumps(plan, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="AI Agents: Gmail Advisor and Storage Agent")
    sub = p.add_subparsers(dest="command", required=True)

    pg = sub.add_parser("gmail", help="Analyze Gmail and optionally apply safe actions")
    pg.add_argument("--promotions-days", type=int, default=90, dest="promotions_days", help="Days threshold for old promotions")
    pg.add_argument("--min-size-mb", type=int, default=10, dest="min_size_mb", help="Min size in MB for 'large' emails")
    pg.add_argument("--limit", type=int, default=500, help="Max emails to inspect for promotions (large capped at 200)")
    pg.add_argument("--apply", action="store_true", help="Apply actions (archive promotions/large; delete or trash duplicates)")
    pg.add_argument("--duplicates", action="store_true", help="Scan for duplicate emails and include in actions")
    pg.add_argument("--hard-delete", action="store_true", help="Permanently delete duplicates instead of moving to trash")
    pg.set_defaults(func=cmd_gmail)

    ps = sub.add_parser("storage", help="Produce consolidated storage plan and optionally apply")
    ps.add_argument("--promotions-days", type=int, default=90, dest="promotions_days", help="Days threshold for old promotions")
    ps.add_argument("--min-size-mb", type=int, default=10, dest="min_size_mb", help="Min size in MB for 'large' emails")
    ps.add_argument("--limit", type=int, default=500, help="Max emails to inspect for promotions (large capped at 200)")
    ps.add_argument("--apply", action="store_true", help="Apply safe actions across services")
    ps.set_defaults(func=cmd_storage)

    pc = sub.add_parser("client", help="Interactive login → choose platform → analyze → approve → apply")
    pc.set_defaults(func=lambda _args: run_client())

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
"""
Gmail operations unified module

- Provides GmailManager (Composio-driven Gmail tooling)
- CLI subcommands for connect, search, label, mark-read, archive, trash, delete
- Extra 'collect' subcommand to surface storage candidates (promotions/large) for advisor
"""

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional
from dotenv import load_dotenv
from composio import Composio

load_dotenv()

COMPOSIO_API_KEY = os.getenv("COMPOSIO_API_KEY")
USER_ID = os.getenv("COMPOSIO_USER_ID", "enter your own")
GMAIL_TOOLKIT = "GMAIL"

SLUGS = {
    "LIST_LABELS": "GMAIL_LIST_LABELS",
    "FETCH_EMAILS": "GMAIL_FETCH_EMAILS",
    "BATCH_MODIFY": "GMAIL_BATCH_MODIFY_MESSAGES",
    "BATCH_DELETE": "GMAIL_BATCH_DELETE_MESSAGES",
    "ADD_LABEL": "GMAIL_ADD_LABEL_TO_EMAIL",
    "TRASH": "GMAIL_MOVE_TO_TRASH",
    "FETCH_MESSAGE": "GMAIL_FETCH_MESSAGE_BY_MESSAGE_ID",
}


def _sleep_backoff(attempt: int) -> None:
    time.sleep(min(1.0 * (2 ** attempt), 20.0))


def _parse_execute_result(resp: Any) -> Any:
    if resp is None:
        return None
    if isinstance(resp, dict):
        for key in ("data", "result", "response", "body"):
            if key in resp:
                return resp[key]
    return resp


class GmailManager:
    def __init__(self, api_key: Optional[str], user_id: str):
        if not api_key:
            print("COMPOSIO_API_KEY is required in environment.")
            sys.exit(1)
        self.client = Composio(api_key=api_key)
        self.user_id = user_id
        self.client.tools.get(user_id=user_id, toolkits=[GMAIL_TOOLKIT])

    def connect(self, auth_config_id: str, allow_multiple: bool = False) -> str:
        req = self.client.connected_accounts.initiate(
            user_id=self.user_id, auth_config_id=auth_config_id, allow_multiple=allow_multiple
        )
        print(f"Visit this URL to authenticate Gmail: {req.redirect_url}")
        req.wait_for_connection()
        return req.id

    def execute(self, name: str, arguments: Dict[str, Any], retries: int = 3) -> Any:
        last_err = None
        for attempt in range(retries):
            try:
                resp = self.client.tools.execute(
                    user_id=self.user_id, tool_name=name, arguments=arguments
                )
                return _parse_execute_result(resp)
            except Exception as e:
                last_err = e
                if attempt < retries - 1:
                    _sleep_backoff(attempt)
                else:
                    raise
        raise last_err

    def list_labels(self) -> Dict[str, str]:
        res = self.execute(SLUGS["LIST_LABELS"], {"user_id": "me"})
        labels = res.get("labels") if isinstance(res, dict) else None
        if not labels:
            return {}
        return {item.get("name", ""): item.get("id", "") for item in labels}

    def resolve_label_ids(self, labels: List[str]) -> List[str]:
        if not labels:
            return []
        system = {
            "INBOX", "STARRED", "IMPORTANT", "SENT", "DRAFT", "SPAM", "TRASH", "UNREAD",
            "CATEGORY_PERSONAL", "CATEGORY_SOCIAL", "CATEGORY_PROMOTIONS", "CATEGORY_UPDATES", "CATEGORY_FORUMS",
        }
        mapping = self.list_labels()
        out: List[str] = []
        for name in labels:
            if name in system:
                out.append(name)
            elif name in mapping:
                out.append(mapping[name])
            else:
                lower_map = {k.lower(): v for k, v in mapping.items()}
                if name.lower() in lower_map:
                    out.append(lower_map[name.lower()])
                else:
                    raise ValueError(f"Label not found: {name}. Create it first or check spelling.")
        return out

    def search_message_ids(self, query: Optional[str], label_ids: Optional[List[str]], limit: int) -> List[str]:
        ids: List[str] = []
        page_token: Optional[str] = None
        while len(ids) < limit:
            page_size = min(200, limit - len(ids))
            payload: Dict[str, Any] = {
                "user_id": "me",
                "max_results": page_size,
                "ids_only": True,
                "include_payload": False,
                "verbose": False,
            }
            if query:
                payload["query"] = query
            if label_ids:
                payload["label_ids"] = label_ids
            if page_token:
                payload["page_token"] = page_token
            res = self.execute(SLUGS["FETCH_EMAILS"], payload)
            messages = []
            next_token = None
            if isinstance(res, dict):
                messages = res.get("messages") or res.get("data") or []
                next_token = res.get("nextPageToken")
            elif isinstance(res, list):
                messages = res
            if messages:
                for m in messages:
                    if isinstance(m, dict) and "id" in m:
                        ids.append(m["id"])
                    elif isinstance(m, str):
                        ids.append(m)
            if not next_token or len(ids) >= limit:
                break
            page_token = next_token
        return ids[:limit]

    def batch_modify(self, message_ids: List[str], add: Optional[List[str]] = None, remove: Optional[List[str]] = None) -> Any:
        chunks = [message_ids[i:i+1000] for i in range(0, len(message_ids), 1000)]
        results = []
        for chunk in chunks:
            args: Dict[str, Any] = {"messageIds": chunk, "userId": "me"}
            if add is not None:
                args["addLabelIds"] = add
            if remove is not None:
                args["removeLabelIds"] = remove
            results.append(self.execute(SLUGS["BATCH_MODIFY"], args))
        return results

    def batch_delete(self, message_ids: List[str]) -> Any:
        chunks = [message_ids[i:i+1000] for i in range(0, len(message_ids), 1000)]
        results = []
        for chunk in chunks:
            args: Dict[str, Any] = {"ids": chunk, "userId": "me"}
            results.append(self.execute(SLUGS["BATCH_DELETE"], args))
        return results

    def move_to_trash(self, message_ids: List[str]) -> Any:
        results = []
        for mid in message_ids:
            results.append(self.execute(SLUGS["TRASH"], {"message_id": mid, "user_id": "me"}))
        return results

    def collect_candidates(self, promotions_days: int = 90, min_size_mb: int = 10, limit: int = 500) -> Dict[str, List[str]]:
        promos = self.search_message_ids(
            query=f"older_than:{promotions_days}d",
            label_ids=self.resolve_label_ids(["CATEGORY_PROMOTIONS"]),
            limit=limit,
        )
        large = self.search_message_ids(query=f"larger:{min_size_mb}M", label_ids=None, limit=min(limit, 200))
        return {"promotions": promos, "large": large}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Gmail manager via Composio")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("connect", help="Start OAuth connection flow")
    c.add_argument("auth_config_id", nargs="?", help="Composio Auth Config ID for Gmail (or set GMAIL_AUTH_CONFIG_ID env)")
    c.add_argument("--allow-multiple", action="store_true", help="Allow multiple accounts")

    sub.add_parser("list-labels", help="List all labels")

    se = sub.add_parser("search", help="Search messages and print IDs")
    se.add_argument("--query", default=None, help="Gmail search query")
    se.add_argument("--label", action="append", help="Label name or system label; can repeat")
    se.add_argument("--limit", type=int, default=50, help="Max messages to retrieve")

    mr = sub.add_parser("mark-read", help="Remove UNREAD label")
    mr.add_argument("--query", default=None)
    mr.add_argument("--label", action="append")
    mr.add_argument("--limit", type=int, default=100)

    ar = sub.add_parser("archive", help="Remove INBOX (archive)")
    ar.add_argument("--query", default=None)
    ar.add_argument("--label", action="append")
    ar.add_argument("--limit", type=int, default=100)

    lab = sub.add_parser("label", help="Apply a label to messages")
    lab.add_argument("label_name", help="Label to apply (must exist or be system)")
    lab.add_argument("--query", default=None)
    lab.add_argument("--limit", type=int, default=100)

    tr = sub.add_parser("trash", help="Move messages to Trash")
    tr.add_argument("--query", default=None)
    tr.add_argument("--label", action="append")
    tr.add_argument("--limit", type=int, default=100)

    de = sub.add_parser("delete", help="Permanently delete messages")
    de.add_argument("--query", default=None)
    de.add_argument("--label", action="append")
    de.add_argument("--limit", type=int, default=100)

    co = sub.add_parser("collect", help="Collect storage candidates and print JSON")
    co.add_argument("--promotions-days", type=int, default=90)
    co.add_argument("--min-size-mb", type=int, default=10)
    co.add_argument("--limit", type=int, default=500)
    co.add_argument("--out", default="", help="Optional path to write JSON")

    return p


def main(argv: Optional[List[str]] = None) -> int:
    argv = argv or sys.argv[1:]
    parser = build_parser()
    args = parser.parse_args(argv)

    api_key = COMPOSIO_API_KEY
    if not api_key:
        print("COMPOSIO_API_KEY is required in environment.")
        return 1

    gm = GmailManager(api_key, USER_ID)

    if args.cmd == "connect":
        auth_config_id = getattr(args, "auth_config_id", None) or os.getenv("GMAIL_AUTH_CONFIG_ID")
        if not auth_config_id:
            print("Provide Auth Config ID as arg or set GMAIL_AUTH_CONFIG_ID.")
            return 1
        conn_id = gm.connect(auth_config_id, allow_multiple=getattr(args, "allow_multiple", False))
        print(f"Connected account id: {conn_id}")
        return 0

    if args.cmd == "list-labels":
        mapping = gm.list_labels()
        for name in sorted(mapping.keys(), key=lambda s: s.lower()):
            print(f"{name}\t{mapping[name]}")
        return 0

    label_ids: Optional[List[str]] = None
    if getattr(args, "label", None):
        label_ids = gm.resolve_label_ids(args.label)

    if args.cmd == "search":
        ids = gm.search_message_ids(args.query, label_ids, args.limit)
        print(json.dumps(ids, indent=2))
        print(f"Total: {len(ids)}")
        return 0

    if args.cmd == "mark-read":
        ids = gm.search_message_ids(args.query, label_ids, args.limit)
        if not ids:
            print("No messages matched.")
            return 0
        res = gm.batch_modify(ids, remove=["UNREAD"])
        print("Applied remove UNREAD to", len(ids), "messages")
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "archive":
        ids = gm.search_message_ids(args.query, label_ids, args.limit)
        if not ids:
            print("No messages matched.")
            return 0
        res = gm.batch_modify(ids, remove=["INBOX"])
        print("Archived", len(ids), "messages (removed INBOX)")
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "label":
        target_ids = gm.resolve_label_ids([args.label_name])
        ids = gm.search_message_ids(args.query, None, args.limit)
        if not ids:
            print("No messages matched.")
            return 0
        res = gm.batch_modify(ids, add=target_ids)
        print(f"Applied label {args.label_name} to {len(ids)} messages")
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "trash":
        ids = gm.search_message_ids(args.query, label_ids, args.limit)
        if not ids:
            print("No messages matched.")
            return 0
        res = gm.move_to_trash(ids)
        print("Moved to Trash:", len(ids))
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "delete":
        ids = gm.search_message_ids(args.query, label_ids, args.limit)
        if not ids:
            print("No messages matched.")
            return 0
        print("WARNING: This will permanently delete", len(ids), "messages. Type 'yes' to continue: ", end="", flush=True)
        confirm = input().strip().lower()
        if confirm != "yes":
            print("Aborted.")
            return 1
        res = gm.batch_delete(ids)
        print("Deleted:", len(ids))
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "collect":
        candidates = gm.collect_candidates(
            promotions_days=args.promotions_days, min_size_mb=args.min_size_mb, limit=args.limit
        )
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump(candidates, f, indent=2)
            print(f"Wrote {args.out}")
        else:
            print(json.dumps(candidates, indent=2))
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
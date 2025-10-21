import os
import json
import asyncio
from typing import Any, Dict, List, Optional, Tuple
from composio import Composio

class GmailAdvisorAgent:
    """Standalone Gmail storage advisor that uses Composio tools.

    Responsibilities:
    - Collect storage candidates (promotions older than N days, large emails)
    - Produce concise suggestions (bullets with counts)
    - Optionally apply safe actions (archive INBOX for those sets)
    """

    def __init__(self, composio_api_key: Optional[str], user_id: Optional[str] = None):
        self.api_key = composio_api_key
        self.user_id = user_id or os.getenv("COMPOSIO_USER_ID", "your own enter here")
        self.client: Optional[Composio] = None
        self.labels_cache: Optional[Dict[str, str]] = None
        if self.api_key:
            try:
                self.client = Composio(api_key=self.api_key)
                _ = self.client.tools.get(user_id=self.user_id, toolkits=["GMAIL"])
            except Exception as e:
                print(f"[GmailAdvisor] Failed to init Composio: {e}")

    def _exec(self, tool: str, args: dict, retries: int = 3) -> Any:
        if not self.client:
            raise RuntimeError("Composio not configured; set COMPOSIO_API_KEY")
        last = None
        import time
        for i in range(retries):
            try:
                # Align with Drive usage: execute(slug=..., arguments=..., user_id=...)
                res = self.client.tools.execute(slug=tool, arguments=args, user_id=self.user_id)
                if isinstance(res, dict):
                    # Unwrap common layers
                    for k in ("response_data", "data", "result", "response", "body"):
                        if k in res and isinstance(res[k], (dict, list)):
                            return res[k]
                return res
            except Exception as e:
                last = e
                if i < retries - 1:
                    time.sleep(min(1.0 * (2 ** i), 6.0))
                else:
                    raise
        raise last  # type: ignore

    def ensure_connection(self) -> None:
        """Ensure Gmail is connected via Composio; initiate OAuth if needed."""
        try:
            # Try a lightweight call
            _ = self._exec("GMAIL_LIST_LABELS", {"user_id": "me"})
            return
        except Exception:
            if not self.client:
                raise
            auth_config_id = os.getenv("GMAIL_AUTH_CONFIG_ID", "ac_GMAIL_AUTH_CONFIG")
            print("\n🔐 Gmail connection required. Starting authentication flow...")
            try:
                req = self.client.connected_accounts.initiate(
                    user_id=self.user_id,
                    auth_config_id=auth_config_id,
                    allow_multiple=False,
                )
                print(f"Visit this URL to authenticate Gmail:\n{req.redirect_url}\n")
                req.wait_for_connection()
                print("✅ Gmail connection established.")
            except Exception as e:
                print(f"Failed to initiate Gmail auth: {e}")
                raise

    def _labels(self) -> Dict[str, str]:
        if self.labels_cache is not None:
            return self.labels_cache
        res = self._exec("GMAIL_LIST_LABELS", {"user_id": "me"})
        labels = None
        if isinstance(res, dict):
            if "labels" in res and isinstance(res["labels"], list):
                labels = res["labels"]
            elif "response_data" in res and isinstance(res["response_data"], dict):
                labels = res["response_data"].get("labels")
        self.labels_cache = {l.get("name", ""): l.get("id", "") for l in (labels or [])}
        return self.labels_cache

    def _resolve(self, names: List[str]) -> List[str]:
        system = {
            "INBOX", "STARRED", "IMPORTANT", "SENT", "DRAFT", "SPAM", "TRASH", "UNREAD",
            "CATEGORY_PERSONAL", "CATEGORY_SOCIAL", "CATEGORY_PROMOTIONS", "CATEGORY_UPDATES", "CATEGORY_FORUMS",
        }
        mapping = self._labels()
        out: List[str] = []
        for n in names:
            if n in system:
                out.append(n)
            elif n in mapping:
                out.append(mapping[n])
            else:
                lower = {k.lower(): v for k, v in mapping.items()}
                if n.lower() in lower:
                    out.append(lower[n.lower()])
        return out

    def _search_ids(self, query: Optional[str], label_ids: Optional[List[str]], limit: int) -> List[str]:
        ids: List[str] = []
        page: Optional[str] = None
        while len(ids) < limit:
            payload = {
                "user_id": "me",
                "max_results": min(200, limit - len(ids)),
                "ids_only": True,
                "include_payload": False,
                "verbose": False,
            }
            if query:
                payload["query"] = query
            if label_ids:
                payload["label_ids"] = label_ids
            if page:
                payload["page_token"] = page
            res = self._exec("GMAIL_FETCH_EMAILS", payload)
            msgs = []
            next_token = None
            if isinstance(res, dict):
                msgs = res.get("messages") or res.get("data") or []
                next_token = res.get("nextPageToken")
            elif isinstance(res, list):
                msgs = res
            for m in msgs:
                if isinstance(m, dict) and "id" in m:
                    ids.append(m["id"])
                elif isinstance(m, str):
                    ids.append(m)
            if not next_token:
                break
            page = next_token
        return ids[:limit]

    def analyze(self, promotions_days: int = 90, min_size_mb: int = 10, limit: int = 500) -> Dict[str, List[str]]:
        promos = self._search_ids(
            query=f"older_than:{promotions_days}d",
            label_ids=self._resolve(["CATEGORY_PROMOTIONS"]),
            limit=limit,
        )
        large = self._search_ids(query=f"larger:{min_size_mb}M", label_ids=None, limit=min(limit, 200))
        return {"promotions": promos, "large": large}

    def suggest(self, promos: List[str], large: List[str]) -> Dict[str, Any]:
        suggestions: List[str] = []
        if promos:
            suggestions.append(f"Archive {len(promos)} old promotions (90d+)")
        if large:
            suggestions.append(f"Review {len(large)} large emails (>=10MB)")
        if not suggestions:
            suggestions.append("Mailbox looks clean in sampled sets")
        return {
            "summary": suggestions,
            "counts": {"promotions": len(promos), "large": len(large)},
            "samples": {"promotions": promos[:10], "large": large[:10]},
        }

    def _fetch_message_meta(self, msg_id: str) -> Optional[Dict[str, Any]]:
        attempts: List[Tuple[str, Dict[str, Any]]] = [
            ("GMAIL_FETCH_MESSAGE_BY_MESSAGE_ID", {"user_id": "me", "message_id": msg_id, "format": "metadata", "metadataHeaders": ["Message-Id", "Subject", "From", "Date"]}),
            ("GMAIL_FETCH_MESSAGE_BY_ID", {"user_id": "me", "id": msg_id, "format": "metadata", "metadataHeaders": ["Message-Id", "Subject", "From", "Date"]}),
            ("GMAIL_GET_MESSAGE", {"user_id": "me", "messageId": msg_id, "format": "metadata", "metadataHeaders": ["Message-Id", "Subject", "From", "Date"]}),
        ]
        for slug, args in attempts:
            try:
                res = self._exec(slug, args)
                if isinstance(res, dict):
                    return res
            except Exception:
                continue
        return None

    @staticmethod
    def _headers_map(payload: Dict[str, Any]) -> Dict[str, str]:
        headers = {}
        try:
            hdrs = payload.get("payload", {}).get("headers", [])
            for h in hdrs:
                name = str(h.get("name", "")).lower()
                val = str(h.get("value", ""))
                if name:
                    headers[name] = val
        except Exception:
            pass
        return headers

    def find_duplicates(self, limit: int = 500) -> Dict[str, Any]:
        ids = self._search_ids(query=None, label_ids=None, limit=limit)
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for mid in ids:
            meta = self._fetch_message_meta(mid) or {}
            hdrs = self._headers_map(meta)
            msgid = hdrs.get("message-id") or hdrs.get("message_id")
            if not msgid:
                # fallback signature: subject+from+date
                sig = (hdrs.get("subject"), hdrs.get("from"), hdrs.get("date"))
                msgid = "|".join([s or "" for s in sig])
            if not msgid:
                continue
            record = {
                "id": meta.get("id") or mid,
                "threadId": meta.get("threadId"),
                "internalDate": int(meta.get("internalDate")) if str(meta.get("internalDate")).isdigit() else None,
                "size": meta.get("sizeEstimate"),
                "messageId": msgid,
            }
            groups.setdefault(msgid, []).append(record)

        delete_ids: List[str] = []
        kept: Dict[str, str] = {}
        for key, arr in list(groups.items()):
            if len(arr) <= 1:
                del groups[key]
                continue
            # keep newest by internalDate
            sorted_arr = sorted(arr, key=lambda x: x.get("internalDate") or 0, reverse=True)
            keep = sorted_arr[0]
            kept[key] = keep.get("id")
            to_delete = [x.get("id") for x in sorted_arr[1:] if x.get("id")]
            delete_ids.extend(to_delete)

        return {"groups": groups, "delete_ids": delete_ids, "kept": kept}

    def move_to_trash(self, message_ids: List[str]) -> int:
        count = 0
        for mid in message_ids:
            try:
                self._exec("GMAIL_MOVE_TO_TRASH", {"userId": "me", "messageId": mid})
                count += 1
            except Exception:
                # fallback: batch modify add TRASH (may not be supported by Gmail, try anyway)
                try:
                    self._exec("GMAIL_BATCH_MODIFY_MESSAGES", {"messageIds": [mid], "userId": "me", "addLabelIds": ["TRASH"]})
                    count += 1
                except Exception:
                    continue
        return count

    def delete_permanently(self, message_ids: List[str]) -> int:
        if not message_ids:
            return 0
        chunks = [message_ids[i:i+1000] for i in range(0, len(message_ids), 1000)]
        deleted = 0
        for c in chunks:
            try:
                self._exec("GMAIL_BATCH_DELETE_MESSAGES", {"ids": c, "userId": "me"})
                deleted += len(c)
            except Exception:
                continue
        return deleted

    def apply(self, promos: List[str], large: List[str], duplicate_ids: Optional[List[str]] = None, hard_delete_duplicates: bool = False) -> Dict[str, int]:
        applied = {"promotions_archived": 0, "large_archived": 0, "duplicates_deleted": 0}
        if promos:
            self._exec("GMAIL_BATCH_MODIFY_MESSAGES", {"messageIds": promos, "userId": "me", "removeLabelIds": ["INBOX"]})
            applied["promotions_archived"] = len(promos)
        if large:
            self._exec("GMAIL_BATCH_MODIFY_MESSAGES", {"messageIds": large, "userId": "me", "removeLabelIds": ["INBOX"]})
            applied["large_archived"] = len(large)
        if duplicate_ids:
            if hard_delete_duplicates:
                applied["duplicates_deleted"] = self.delete_permanently(duplicate_ids)
            else:
                applied["duplicates_deleted"] = self.move_to_trash(duplicate_ids)
        return applied

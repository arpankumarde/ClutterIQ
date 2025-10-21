import os
import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from composio import Composio

COMPOSIO_API_KEY = os.getenv("COMPOSIO_API_KEY", "enter your own")
USER_ID = os.getenv("COMPOSIO_USER_ID", "PLease enter your own")
GOOGLEDRIVE_AUTH_CONFIG_ID = os.getenv("GOOGLEDRIVE_AUTH_CONFIG_ID", "enter your own")

composio = Composio(api_key=COMPOSIO_API_KEY)


def _parse_list_response(resp: Any) -> Dict[str, Any]:
    files: List[Dict[str, Any]] = []
    next_page: Optional[str] = None
    if isinstance(resp, dict):
        for layer in (None, "response_data", "data"):
            payload = resp if layer is None else resp.get(layer)
            if isinstance(payload, dict):
                if isinstance(payload.get("files"), list):
                    files = payload.get("files", [])
                if payload.get("nextPageToken"):
                    next_page = payload.get("nextPageToken")
                if files:
                    break
    return {"files": files, "nextPageToken": next_page}


def _execute_list(arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Try GOOGLEDRIVE_FIND_FILE first, then fallback to GOOGLEDRIVE_LIST_FILES with retries/backoff.

    Also progressively relax the request (smaller page, fewer fields) if server errors persist.
    """
    attempts = [
        ("GOOGLEDRIVE_FIND_FILE", arguments),
        ("GOOGLEDRIVE_LIST_FILES", arguments),
    ]

    light_args = dict(arguments)
    if "pageSize" in light_args:
        light_args["pageSize"] = min(int(light_args["pageSize"]), 200)
    light_args["fields"] = "nextPageToken,files(id,name,mimeType,size,createdTime,modifiedTime,parents)"
    attempts += [
        ("GOOGLEDRIVE_FIND_FILE", light_args),
        ("GOOGLEDRIVE_LIST_FILES", light_args),
    ]

    last_err = None
    for slug, args in attempts:
        for i in range(3):
            try:
                resp = composio.tools.execute(slug=slug, arguments=args, user_id=USER_ID)
                return _parse_list_response(resp)
            except Exception as e:
                last_err = e
                import time
                time.sleep(0.5 * (i + 1))
                continue
    if os.path.exists("drive_inventory.json"):
        try:
            with open("drive_inventory.json", "r", encoding="utf-8") as fh:
                cached = json.load(fh)
            files = cached.get("files", [])
            return {"files": files, "nextPageToken": None}
        except Exception:
            pass
    raise RuntimeError(f"Listing failed after retries: {last_err}")


def ensure_connection() -> None:
    """Attempt a small list call; if unauthorized or missing connection, guide user through auth and wait."""
    try:
        _execute_list(
            {
                "pageSize": 1,
                "fields": "nextPageToken,files(id)",
                "supportsAllDrives": True,
                "includeItemsFromAllDrives": True,
                "q": "trashed = false",
            }
        )
        return
    except Exception as e:
        msg = str(e).lower()
        needs_auth = any(k in msg for k in ["unauthorized", "401", "connect", "auth"]) or True
        if needs_auth:
            print("\n🔐 Google Drive connection required. Starting authentication flow...")
            connection_request = composio.connected_accounts.initiate(
                user_id=USER_ID,
                auth_config_id=GOOGLEDRIVE_AUTH_CONFIG_ID,
                allow_multiple=False,
            )
            print(f"Visit this URL to authenticate Google Drive:\n{connection_request.redirect_url}\n")
            connection_request.wait_for_connection()
            print("✅ Connection established.")
        else:
            raise


def list_all_items() -> Dict[str, List[Dict[str, Any]]]:
    print("\n📂 Listing all Google Drive items (files and folders)...")
    ensure_connection()

    all_files: List[Dict[str, Any]] = []
    all_folders: List[Dict[str, Any]] = []
    token: Optional[str] = None
    page = 0

    while True:
        page += 1
        args: Dict[str, Any] = {
            "pageSize": 500,
            "fields": "nextPageToken,files(id,name,size,mimeType,createdTime,modifiedTime,parents)",
            "supportsAllDrives": True,
            "includeItemsFromAllDrives": True,
            "spaces": "drive",
            "q": "trashed = false",
        }
        if token:
            args["pageToken"] = token

        parsed = _execute_list(args)
        files = parsed.get("files", [])
        token = parsed.get("nextPageToken")

        for f in files:
            item = {
                "id": f.get("id"),
                "name": f.get("name"),
                "mimeType": f.get("mimeType"),
                "size": int(f.get("size")) if f.get("size") not in (None, "") else None,
                "createdTime": f.get("createdTime"),
                "modifiedTime": f.get("modifiedTime"),
                # md5Checksum and webViewLink can be fetched on-demand per file if needed
                "md5Checksum": f.get("md5Checksum"),
                "webViewLink": f.get("webViewLink"),
                "parents": f.get("parents", []),
            }
            if (f.get("mimeType") or "").lower() == "application/vnd.google-apps.folder":
                all_folders.append(item)
            else:
                all_files.append(item)

        print(f"   • Page {page}: fetched {len(files)} items; totals => files: {len(all_files)}, folders: {len(all_folders)}")
        if not token:
            break

    out = {
        "generatedAt": datetime.utcnow().isoformat() + "Z",
        "files": all_files,
        "folders": all_folders,
        "counts": {"files": len(all_files), "folders": len(all_folders)},
    }
    with open("drive_inventory.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    print("💾 Saved inventory to drive_inventory.json")

    return {"files": all_files, "folders": all_folders}


def _get_file_metadata(file_id: str) -> Optional[Dict[str, Any]]:
    try:
        resp = composio.tools.execute(
            slug="GOOGLEDRIVE_GET_FILE_METADATA",
            arguments={"file_id": file_id, "fields": "id,name,mimeType,size,md5Checksum,modifiedTime,createdTime,parents"},
            user_id=USER_ID,
        )

        data = resp
        if isinstance(data, dict):
            for key in ("response_data", "data"):
                if isinstance(data.get(key), dict):
                    data = data.get(key)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _normalize_workspace_name(name: str) -> str:
    if not isinstance(name, str):
        return ""
    n = name.strip()

    prefixes = ["copy of ", "copyof "]
    for p in prefixes:
        if n.lower().startswith(p):
            n = n[len(p):].strip()
            break
    lowers = n.lower()
    for suffix in [" - copy", " (copy)"]:
        if lowers.endswith(suffix):
            n = n[: -len(suffix)].strip()
            lowers = n.lower()
    import re
    n = re.sub(r"\s*\(\d+\)\s*$", "", n).strip()
    n = " ".join(n.split())
    return n.lower()


def find_duplicates(files: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    print("\n🔎 Finding duplicates (checksum, then name+size)...")

    by_checksum: Dict[str, List[Dict[str, Any]]] = {}
    for f in files:
        if not f.get("md5Checksum"):
            continue
        by_checksum.setdefault(f["md5Checksum"], []).append(f)

    duplicates: Dict[str, List[Dict[str, Any]]] = {}
    for chksum, group in by_checksum.items():
        if len(group) > 1:
            duplicates[f"checksum_{chksum[:8]}"] = group

    by_name_size: Dict[str, List[Dict[str, Any]]] = {}
    for f in files:
        size = f.get("size")
        name = f.get("name")
        if size is None or not name:
            continue
        key = f"{name}::{size}"
        by_name_size.setdefault(key, []).append(f)

    for key, group in by_name_size.items():
        if len(group) > 1:
            ids = {x.get("id") for x in group}
            already = any(any(item.get("id") in ids for item in g) for g in duplicates.values())
            if not already:
                duplicates[f"namesize_{key[:50]}"] = group

    def is_workspace(mime: Optional[str]) -> bool:
        return isinstance(mime, str) and mime.startswith("application/vnd.google-apps")

    by_ws_basename: Dict[str, List[Dict[str, Any]]] = {}
    for f in files:
        mime = f.get("mimeType")
        name = f.get("name")
        if not is_workspace(mime) or not name:
            continue
        base = _normalize_workspace_name(name)
        key = f"{mime}::{base}"
        by_ws_basename.setdefault(key, []).append(f)

    for key, group in by_ws_basename.items():
        if len(group) > 1:
            ids = {x.get("id") for x in group}
            already = any(any(item.get("id") in ids for item in g) for g in duplicates.values())
            if not already:
                duplicates[f"gwsname_{key[:60]}"] = group

    for key, group in list(duplicates.items()):
        if key.startswith("namesize_"):
            enriched: List[Dict[str, Any]] = []
            checksums = set()
            for item in group:
                if not item.get("md5Checksum") and not is_workspace(item.get("mimeType")):
                    meta = _get_file_metadata(item.get("id"))
                    if isinstance(meta, dict) and meta.get("md5Checksum"):
                        item = {**item, "md5Checksum": meta.get("md5Checksum")}
                if item.get("md5Checksum"):
                    checksums.add(item["md5Checksum"])
                enriched.append(item)
            if len([e for e in enriched if e.get("md5Checksum")]) >= 2 and len(checksums) > 1:
                pass
            duplicates[key] = enriched

    total_reclaim = 0
    for group in duplicates.values():
        sizes = [x.get("size") or 0 for x in group]
        sizes.sort(reverse=True)
        total_reclaim += sum(sizes[1:])

    print(f"   • Duplicate groups: {len(duplicates)} | Potential space to free: {total_reclaim/(1024*1024):.2f} MB")

    with open("drive_duplicates.json", "w", encoding="utf-8") as fh:
        json.dump({
            "generatedAt": datetime.utcnow().isoformat() + "Z",
            "duplicateGroups": duplicates,
            "potentialSpaceFreedBytes": total_reclaim,
        }, fh, indent=2)
    print("💾 Saved duplicate report to drive_duplicates.json")

    shown = 0
    for gid, group in duplicates.items():
        print(f"\n— Group: {gid} ({len(group)} files)")
        for item in group[:3]:
            print(f"   · {item.get('name')}  |  {item.get('size')} bytes  |  {item.get('id')}")
        shown += 1
        if shown >= 5:
            print("   … (more groups omitted) …")
            break

    return duplicates


def build_drive_plan() -> Dict[str, Any]:
    inventory = list_all_items()
    files = inventory.get("files", [])
    dups = find_duplicates(files)
    total_groups = len(dups)
    total_candidates = sum(len(v) for v in dups.values())
    to_delete = max(0, total_candidates - total_groups)
    return {
        "summary": [
            f"Drive: {total_groups} duplicate groups",
            f"Drive: {to_delete} files can be deleted (keeping newest in each group)",
        ],
        "details": {
            "duplicateGroups": dups,
        },
    }


def apply_drive_plan(plan: Dict[str, Any], move_to_trash: bool = True) -> Dict[str, int]:
    """Delete or trash duplicates based on a plan from build_drive_plan."""
    groups = plan.get("details", {}).get("duplicateGroups", {})
    deleted = 0
    for _, group in groups.items():
        sorted_group = sorted(group, key=lambda x: x.get("modifiedTime") or "", reverse=True)
        victims = [x for x in sorted_group[1:] if x.get("id")]
        for v in victims:
            fid = v.get("id")
            try:
                if move_to_trash:
                    composio.tools.execute(slug="GOOGLEDRIVE_TRASH_FILE", arguments={"file_id": fid}, user_id=USER_ID)
                else:
                    composio.tools.execute(slug="GOOGLEDRIVE_DELETE_FILE", arguments={"file_id": fid}, user_id=USER_ID)
                deleted += 1
            except Exception:
                continue
    return {"drive_duplicates_deleted": deleted}


def main():
    try:
        tools = composio.tools.get(user_id=USER_ID, toolkits=["GOOGLEDRIVE"])
        print("Tools query successful.")
    except Exception:
        pass

    inventory = list_all_items()
    files = inventory.get("files", [])
    folders = inventory.get("folders", [])
    print(f"\n📊 Summary: {len(files)} files, {len(folders)} folders")

    find_duplicates(files)


if __name__ == "__main__":
    main()
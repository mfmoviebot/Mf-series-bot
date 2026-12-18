"""Firebase persistence for indexed media and bounded title lookup."""
import re
import uuid
from datetime import datetime, timedelta, timezone
from datetime import datetime, timezone
from database.firebase import FirebaseStore

store = FirebaseStore()


def normalize_title(value):
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def lookup_key(value):
    return normalize_title(value).replace(" ", "_")


def make_lookup_entry(uid, record):
    title = record.get("movie_title") or record.get("series_name") or ""
    normalized = normalize_title(title)
    if not normalized:
        return None
    return normalized[0], lookup_key(normalized), {"file_unique_id": uid, "search_title": normalized}


async def index_file(uid, record, persistence=None):
    """Claim UID transactionally, then publish file and searchable lookup atomically."""
    dbstore = persistence or store
    claim_path = "file_unique_ids/" + str(uid)
    reservation = {"state": "indexing", "token": uuid.uuid4().hex, "reserved_at": datetime.now(timezone.utc).isoformat()}
    def reserve(current):
        if current is None:
            return reservation
        if isinstance(current, dict) and current.get("state") == "indexing":
            try:
                age = datetime.now(timezone.utc) - datetime.fromisoformat(current["reserved_at"].replace("Z", "+00:00"))
                if age > timedelta(minutes=10):
                    return reservation
            except (KeyError, TypeError, ValueError):
                return reservation
        return current
    claimed = await dbstore.transaction(claim_path, reserve)
    # Firebase transaction can return the existing value when another indexer won.
    if claimed != reservation:
        return False

    file_key = str(uid)
    lookup = make_lookup_entry(file_key, record)
    updates = {"files/" + file_key: record, claim_path: {"state": "indexed", "file_id": file_key}}
    if lookup:
        initial, title_key, entry = lookup
        updates[f"search_index/{initial}/{title_key}/{file_key}"] = entry
    try:
        await dbstore.update("", updates)
    except Exception:
        # Release only our reservation so a later delivery can retry indexing.
        await dbstore.transaction(claim_path, lambda current: None if current == reservation else current)
        raise
    return True


async def find_title_candidates(query, limit=50):
    """Fetch a bounded prefix window, never the full search_index branch."""
    normalized = normalize_title(query)
    if not normalized:
        return {}
    initial = normalized[0]
    ref = store.ref("search_index/" + initial)
    async def fetch(start, count, required_prefix):
        result = await __import__("asyncio").to_thread(
            lambda: ref.order_by_key().start_at(start).limit_to_first(count).get()
        )
        records = {}
        for title_key, entries in (result or {}).items():
            if not title_key.startswith(required_prefix):
                continue
            for uid, entry in (entries or {}).items():
                if len(records) >= limit:
                    return records
                records[uid] = {**entry, "search_title": entry.get("search_title") or title_key.replace("_", " ")}
        return records

    # Prefer direct prefix results. If none exist, search a bounded first-letter
    # window so the fuzzy ranker can correct interior misspellings.
    records = await fetch(lookup_key(normalized), max(1, min(int(limit), 100)), lookup_key(normalized))
    if records:
        return records
    return await fetch(initial, max(1, min(int(limit) * 3, 100)), initial)

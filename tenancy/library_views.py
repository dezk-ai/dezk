"""Member-scoped Saved Library views (favorites, collections, and saved searches).

Each record stores a lightweight reference scoped to the signed-in member's
organization and membership. It never copies file bytes and never grants access:
opening any saved item still uses the authorized endpoint for that object.
These checks are application guards.
"""
import json
import re

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .models import InboundApp, Membership, PublishedPage, SavedCollection, SavedItem, SavedSearch
from .views import selected

MAX_ITEMS = 500
MAX_COLLECTIONS = 50
MAX_SEARCHES = 50
MAX_BODY = 16 * 1024
MAX_TITLE = 200
MAX_NAME = 64
MAX_QUERY = 200
MAX_PATH = 512
MAX_SNIPPET = 240
MAX_BOT_NAME = 80
MAX_FILE_TYPE = 80
UNAVAILABLE_DASHBOARD = "This dashboard is no longer available."

UUID_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
DASHBOARD_KINDS = ("page", "app", "file")

ALLOWED_CREATE_KEYS = {"kind", "title", "collection_id", "metadata"}
ALLOWED_ITEM_UPDATE_KEYS = {"action", "title", "collection_id"}
ALLOWED_COLLECTION_KEYS = {"name"}
ALLOWED_COLLECTION_UPDATE_KEYS = {"action", "name"}
ALLOWED_SEARCH_KEYS = {"query", "name"}
ALLOWED_SEARCH_UPDATE_KEYS = {"action", "name"}

METADATA_KEYS = {
    SavedItem.KIND_CHAT: {"conversation", "bot", "bot_name"},
    SavedItem.KIND_MESSAGE: {"conversation", "message", "bot", "bot_name", "snippet", "turn"},
    SavedItem.KIND_FILE: {"path", "conversation", "message", "file_id", "file_type"},
    SavedItem.KIND_DASHBOARD: {"page_id", "app_id", "path", "bot", "bot_name", "dashboard_kind"},
}


def _member_or_error(request):
    if not request.user.is_authenticated:
        return None, JsonResponse({"error": "Sign in required."}, status=401)
    member = selected(request)
    if member is None:
        return None, JsonResponse({"error": "No active company membership."}, status=404)
    return member, None


def _parse_json(request):
    if len(request.body) > MAX_BODY:
        return None, JsonResponse({"error": "Request body is too large."}, status=400)
    try:
        value = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return None, JsonResponse({"error": "Invalid JSON body."}, status=400)
    if not isinstance(value, dict):
        return None, JsonResponse({"error": "Expected a JSON object."}, status=400)
    return value, None


def _clean_text(value, max_len, *, required=False, allow_newline=False):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if required and not text:
        return None
    if len(text) > max_len:
        return None
    if allow_newline:
        if any(ord(ch) < 32 and ch not in ("\n", "\t") or ord(ch) == 127 for ch in text):
            return None
    elif CONTROL_RE.search(text):
        return None
    return text


def _clean_uuid(value):
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if not UUID_RE.fullmatch(normalized):
        return None
    return normalized


def _clean_path(value):
    if not isinstance(value, str):
        return None
    path = value.strip()
    if not path or len(path) > MAX_PATH or CONTROL_RE.search(path):
        return None
    if path.startswith("/") or "\\" in path or "\x00" in path:
        return None
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return path


def _validate_metadata(kind, raw):
    if not isinstance(raw, dict):
        return None, None, "Invalid item metadata."
    allowed = METADATA_KEYS[kind]
    if not set(raw).issubset(allowed):
        return None, None, "Unexpected metadata field."
    meta = {}

    if kind == SavedItem.KIND_CHAT:
        conversation = _clean_uuid(raw.get("conversation"))
        if not conversation:
            return None, None, "A valid conversation ID is required."
        meta["conversation"] = conversation
        if "bot" in raw and raw["bot"] not in (None, ""):
            bot = _clean_uuid(raw["bot"])
            if not bot:
                return None, None, "Invalid agent ID."
            meta["bot"] = bot
        if "bot_name" in raw and raw["bot_name"] not in (None, ""):
            bot_name = _clean_text(raw["bot_name"], MAX_BOT_NAME)
            if bot_name is None:
                return None, None, "Invalid agent name."
            meta["bot_name"] = bot_name
        return f"chat:{conversation}", meta, None

    if kind == SavedItem.KIND_MESSAGE:
        conversation = _clean_uuid(raw.get("conversation"))
        message = _clean_uuid(raw.get("message"))
        if not conversation or not message:
            return None, None, "Valid conversation and message IDs are required."
        meta["conversation"] = conversation
        meta["message"] = message
        if "bot" in raw and raw["bot"] not in (None, ""):
            bot = _clean_uuid(raw["bot"])
            if not bot:
                return None, None, "Invalid agent ID."
            meta["bot"] = bot
        if "bot_name" in raw and raw["bot_name"] not in (None, ""):
            bot_name = _clean_text(raw["bot_name"], MAX_BOT_NAME)
            if bot_name is None:
                return None, None, "Invalid agent name."
            meta["bot_name"] = bot_name
        if "snippet" in raw and raw["snippet"] not in (None, ""):
            snippet = _clean_text(raw["snippet"], MAX_SNIPPET, allow_newline=True)
            if snippet is None:
                return None, None, "Invalid message snippet."
            meta["snippet"] = snippet
        if "turn" in raw and raw["turn"] is not None:
            if type(raw["turn"]) is not int or raw["turn"] < 0:
                return None, None, "Invalid turn number."
            meta["turn"] = raw["turn"]
        return f"message:{conversation}:{message}", meta, None

    if kind == SavedItem.KIND_FILE:
        path = _clean_path(raw.get("path"))
        if not path:
            return None, None, "A valid relative file path is required."
        meta["path"] = path
        for key in ("conversation", "message", "file_id"):
            if key in raw and raw[key] not in (None, ""):
                val = _clean_uuid(raw[key])
                if not val:
                    return None, None, f"Invalid {key} ID."
                meta[key] = val
        if "file_type" in raw and raw["file_type"] not in (None, ""):
            file_type = _clean_text(raw["file_type"], MAX_FILE_TYPE)
            if file_type is None:
                return None, None, "Invalid file type."
            meta["file_type"] = file_type
        return f"file:{path}", meta, None

    # SavedItem.KIND_DASHBOARD
    has_page = raw.get("page_id") not in (None, "")
    has_app = raw.get("app_id") not in (None, "")
    has_path = raw.get("path") not in (None, "")
    if sum((has_page, has_app, has_path)) != 1:
        return None, None, "A dashboard reference must name exactly one page, app, or file path."
    if has_page:
        page_id = _clean_uuid(raw["page_id"])
        if not page_id:
            return None, None, "Invalid page ID."
        meta["page_id"] = page_id
        ref_key = f"dashboard:page:{page_id}"
        default_dk = "page"
    elif has_app:
        app_id = _clean_uuid(raw["app_id"])
        if not app_id:
            return None, None, "Invalid app ID."
        meta["app_id"] = app_id
        ref_key = f"dashboard:app:{app_id}"
        default_dk = "app"
    else:
        path = _clean_path(raw["path"])
        if not path:
            return None, None, "A valid relative dashboard path is required."
        meta["path"] = path
        ref_key = f"dashboard:file:{path}"
        default_dk = "file"
    if "dashboard_kind" in raw and raw["dashboard_kind"] not in (None, ""):
        dk = raw["dashboard_kind"]
        if dk not in DASHBOARD_KINDS:
            return None, None, "Invalid dashboard kind."
        meta["dashboard_kind"] = dk
    else:
        meta["dashboard_kind"] = default_dk
    if "bot" in raw and raw["bot"] not in (None, ""):
        bot = _clean_uuid(raw["bot"])
        if not bot:
            return None, None, "Invalid agent ID."
        meta["bot"] = bot
    if "bot_name" in raw and raw["bot_name"] not in (None, ""):
        bot_name = _clean_text(raw["bot_name"], MAX_BOT_NAME)
        if bot_name is None:
            return None, None, "Invalid agent name."
        meta["bot_name"] = bot_name
    return ref_key, meta, None


def _resolve_collection(member, collection_id):
    if collection_id in (None, ""):
        return None, None
    cid = _clean_uuid(collection_id)
    if not cid:
        return None, JsonResponse({"error": "Invalid collection ID."}, status=400)
    collection = SavedCollection.objects.filter(
        id=cid,
        organization_id=member.organization_id,
        membership=member,
    ).first()
    if collection is None:
        return None, JsonResponse({"error": "Collection not found."}, status=404)
    return collection, None


def _dashboard_availability(member, items):
    page_ids = []
    app_ids = []
    for item in items:
        if item.kind != SavedItem.KIND_DASHBOARD or not isinstance(item.metadata, dict):
            continue
        if "page_id" in item.metadata:
            page_ids.append(item.metadata["page_id"])
        elif "app_id" in item.metadata:
            app_ids.append(item.metadata["app_id"])

    pages = {}
    if page_ids:
        for row in PublishedPage.objects.filter(
            id__in=page_ids,
            membership__organization_id=member.organization_id,
        ).only("id", "membership_id", "state", "visibility"):
            pages[str(row.id)] = row

    apps = {}
    if app_ids:
        for row in InboundApp.objects.filter(
            id__in=app_ids,
            membership__organization_id=member.organization_id,
        ).only("id", "membership_id", "state", "visibility"):
            apps[str(row.id)] = row

    status = {}
    for item in items:
        if item.kind != SavedItem.KIND_DASHBOARD or not isinstance(item.metadata, dict):
            status[str(item.id)] = (True, "")
            continue
        if "page_id" in item.metadata:
            row = pages.get(item.metadata["page_id"])
            ok = (
                row is not None
                and row.state == PublishedPage.State.ACTIVE
                and (row.membership_id == member.id or row.visibility == InboundApp.Visibility.COMPANY)
            )
            status[str(item.id)] = (ok, "" if ok else UNAVAILABLE_DASHBOARD)
        elif "app_id" in item.metadata:
            row = apps.get(item.metadata["app_id"])
            ok = (
                row is not None
                and row.state in (InboundApp.State.ACTIVE, InboundApp.State.PAUSED)
                and (row.membership_id == member.id or row.visibility == InboundApp.Visibility.COMPANY)
            )
            status[str(item.id)] = (ok, "" if ok else UNAVAILABLE_DASHBOARD)
        else:
            status[str(item.id)] = (True, "")
    return status


def _serialize_collection(row):
    return {
        "id": str(row.id),
        "name": row.name,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _serialize_item(row, available=True, unavailable_reason=""):
    data = {
        "id": str(row.id),
        "kind": row.kind,
        "ref_key": row.ref_key,
        "title": row.title,
        "metadata": row.metadata if isinstance(row.metadata, dict) else {},
        "collection_id": str(row.collection_id) if row.collection_id else None,
        "available": available,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }
    if unavailable_reason:
        data["unavailable_reason"] = unavailable_reason
    return data


def _serialize_search(row):
    return {
        "id": str(row.id),
        "name": row.name,
        "query": row.query,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


@never_cache
@require_GET
def library_list(request):
    """Return the signed-in member's collections, saved items, and saved searches."""
    member, err = _member_or_error(request)
    if err:
        return err
    collections = list(
        SavedCollection.objects.filter(
            organization_id=member.organization_id,
            membership=member,
        )
    )
    items = list(
        SavedItem.objects.filter(
            organization_id=member.organization_id,
            membership=member,
        )
    )
    searches = list(
        SavedSearch.objects.filter(
            organization_id=member.organization_id,
            membership=member,
        )
    )
    availability = _dashboard_availability(member, items)
    return JsonResponse({
        "collections": [_serialize_collection(c) for c in collections],
        "items": [
            _serialize_item(item, *availability.get(str(item.id), (True, "")))
            for item in items
        ],
        "searches": [_serialize_search(s) for s in searches],
    })


@never_cache
@require_POST
def library_items(request):
    """Create or update a saved item reference for the signed-in member."""
    member, err = _member_or_error(request)
    if err:
        return err
    payload, err = _parse_json(request)
    if err:
        return err
    if not set(payload).issubset(ALLOWED_CREATE_KEYS):
        return JsonResponse({"error": "Unexpected field."}, status=400)
    kind = payload.get("kind")
    if kind not in SavedItem.KINDS:
        return JsonResponse({"error": "Invalid item kind."}, status=400)
    title = _clean_text(payload.get("title"), MAX_TITLE, required=True)
    if title is None:
        return JsonResponse({"error": "A title of 1 to 200 characters is required."}, status=400)
    ref_key, meta, meta_err = _validate_metadata(kind, payload.get("metadata"))
    if meta_err:
        return JsonResponse({"error": meta_err}, status=400)
    collection, err = _resolve_collection(member, payload.get("collection_id"))
    if err:
        return err

    with transaction.atomic():
        Membership.objects.select_for_update().filter(pk=member.pk).values_list("pk").first()
        existing = SavedItem.objects.filter(
            organization_id=member.organization_id,
            membership=member,
            kind=kind,
            ref_key=ref_key,
        ).first()
        if existing is not None:
            existing.title = title
            existing.metadata = meta
            if "collection_id" in payload:
                existing.collection = collection
            existing.save(update_fields=["title", "metadata", "collection", "updated_at"])
            item = existing
            created = False
        else:
            if SavedItem.objects.filter(organization_id=member.organization_id, membership=member).count() >= MAX_ITEMS:
                return JsonResponse({"error": f"You can save at most {MAX_ITEMS} items."}, status=400)
            try:
                with transaction.atomic():
                    item = SavedItem.objects.create(
                        organization_id=member.organization_id,
                        membership=member,
                        collection=collection,
                        kind=kind,
                        ref_key=ref_key,
                        title=title,
                        metadata=meta,
                    )
                    created = True
            except IntegrityError:
                item = SavedItem.objects.filter(
                    organization_id=member.organization_id,
                    membership=member,
                    kind=kind,
                    ref_key=ref_key,
                ).first()
                if item is None:
                    raise
                item.title = title
                item.metadata = meta
                if "collection_id" in payload:
                    item.collection = collection
                item.save(update_fields=["title", "metadata", "collection", "updated_at"])
                created = False
    ok, reason = _dashboard_availability(member, [item])[str(item.id)]
    return JsonResponse({"item": _serialize_item(item, ok, reason)}, status=201 if created else 200)


@never_cache
@require_POST
def library_item_detail(request, item_id):
    """Update or remove a single saved item owned by the signed-in member."""
    member, err = _member_or_error(request)
    if err:
        return err
    item = SavedItem.objects.filter(
        id=item_id,
        organization_id=member.organization_id,
        membership=member,
    ).first()
    if item is None:
        return JsonResponse({"error": "Saved item not found."}, status=404)
    payload, err = _parse_json(request)
    if err:
        return err
    if not set(payload).issubset(ALLOWED_ITEM_UPDATE_KEYS):
        return JsonResponse({"error": "Unexpected field."}, status=400)
    action = payload.get("action")
    if action == "delete":
        item.delete()
        return JsonResponse({"deleted": True})
    if action != "update":
        return JsonResponse({"error": "Invalid action."}, status=400)

    update_fields = ["updated_at"]
    if "title" in payload:
        title = _clean_text(payload["title"], MAX_TITLE, required=True)
        if title is None:
            return JsonResponse({"error": "A title of 1 to 200 characters is required."}, status=400)
        item.title = title
        update_fields.append("title")
    if "collection_id" in payload:
        collection, err = _resolve_collection(member, payload["collection_id"])
        if err:
            return err
        item.collection = collection
        update_fields.append("collection")
    item.save(update_fields=update_fields)
    ok, reason = _dashboard_availability(member, [item])[str(item.id)]
    return JsonResponse({"item": _serialize_item(item, ok, reason)})


@never_cache
@require_POST
def library_collections(request):
    """Create a named collection for the signed-in member."""
    member, err = _member_or_error(request)
    if err:
        return err
    payload, err = _parse_json(request)
    if err:
        return err
    if set(payload) != ALLOWED_COLLECTION_KEYS:
        return JsonResponse({"error": "Provide a collection name."}, status=400)
    name = _clean_text(payload.get("name"), MAX_NAME, required=True)
    if name is None:
        return JsonResponse({"error": "A collection name of 1 to 64 characters is required."}, status=400)
    with transaction.atomic():
        Membership.objects.select_for_update().filter(pk=member.pk).values_list("pk").first()
        if SavedCollection.objects.filter(
            organization_id=member.organization_id,
            membership=member,
        ).count() >= MAX_COLLECTIONS:
            return JsonResponse({"error": f"You can create at most {MAX_COLLECTIONS} collections."}, status=400)
        try:
            with transaction.atomic():
                row = SavedCollection.objects.create(
                    organization_id=member.organization_id,
                    membership=member,
                    name=name,
                )
        except IntegrityError:
            return JsonResponse({"error": "A collection with that name already exists."}, status=409)
    return JsonResponse({"collection": _serialize_collection(row)}, status=201)


@never_cache
@require_POST
def library_collection_detail(request, collection_id):
    """Rename or delete a collection owned by the signed-in member.

    Deleting a collection keeps all saved items (their collection becomes null)
    and never deletes underlying chats, files, or dashboards.
    """
    member, err = _member_or_error(request)
    if err:
        return err
    row = SavedCollection.objects.filter(
        id=collection_id,
        organization_id=member.organization_id,
        membership=member,
    ).first()
    if row is None:
        return JsonResponse({"error": "Collection not found."}, status=404)
    payload, err = _parse_json(request)
    if err:
        return err
    if not set(payload).issubset(ALLOWED_COLLECTION_UPDATE_KEYS):
        return JsonResponse({"error": "Unexpected field."}, status=400)
    action = payload.get("action")
    if action == "delete":
        row.delete()
        return JsonResponse({"deleted": True})
    if action != "rename":
        return JsonResponse({"error": "Invalid action."}, status=400)
    name = _clean_text(payload.get("name"), MAX_NAME, required=True)
    if name is None:
        return JsonResponse({"error": "A collection name of 1 to 64 characters is required."}, status=400)
    row.name = name
    try:
        with transaction.atomic():
            row.save(update_fields=["name", "updated_at"])
    except IntegrityError:
        return JsonResponse({"error": "A collection with that name already exists."}, status=409)
    return JsonResponse({"collection": _serialize_collection(row)})


@never_cache
@require_POST
def library_searches(request):
    """Save or update a frequent conversation search for the signed-in member."""
    member, err = _member_or_error(request)
    if err:
        return err
    payload, err = _parse_json(request)
    if err:
        return err
    if not set(payload).issubset(ALLOWED_SEARCH_KEYS):
        return JsonResponse({"error": "Unexpected field."}, status=400)
    query = _clean_text(payload.get("query"), MAX_QUERY, required=True)
    if query is None:
        return JsonResponse({"error": "A search query of 1 to 200 characters is required."}, status=400)
    if "name" in payload and payload["name"] not in (None, ""):
        name = _clean_text(payload["name"], MAX_NAME, required=True)
        if name is None:
            return JsonResponse({"error": "A name of 1 to 64 characters is required."}, status=400)
    else:
        name = query[:MAX_NAME]

    with transaction.atomic():
        Membership.objects.select_for_update().filter(pk=member.pk).values_list("pk").first()
        existing = SavedSearch.objects.filter(
            organization_id=member.organization_id,
            membership=member,
            query=query,
        ).first()
        if existing is not None:
            existing.name = name
            existing.save(update_fields=["name", "updated_at"])
            row = existing
            created = False
        else:
            if SavedSearch.objects.filter(
                organization_id=member.organization_id,
                membership=member,
            ).count() >= MAX_SEARCHES:
                return JsonResponse({"error": f"You can save at most {MAX_SEARCHES} searches."}, status=400)
            try:
                with transaction.atomic():
                    row = SavedSearch.objects.create(
                        organization_id=member.organization_id,
                        membership=member,
                        name=name,
                        query=query,
                    )
                    created = True
            except IntegrityError:
                row = SavedSearch.objects.filter(
                    organization_id=member.organization_id,
                    membership=member,
                    query=query,
                ).first()
                if row is None:
                    raise
                row.name = name
                row.save(update_fields=["name", "updated_at"])
                created = False
    return JsonResponse({"search": _serialize_search(row)}, status=201 if created else 200)


@never_cache
@require_POST
def library_search_detail(request, search_id):
    """Rename or remove a saved search owned by the signed-in member."""
    member, err = _member_or_error(request)
    if err:
        return err
    row = SavedSearch.objects.filter(
        id=search_id,
        organization_id=member.organization_id,
        membership=member,
    ).first()
    if row is None:
        return JsonResponse({"error": "Saved search not found."}, status=404)
    payload, err = _parse_json(request)
    if err:
        return err
    if not set(payload).issubset(ALLOWED_SEARCH_UPDATE_KEYS):
        return JsonResponse({"error": "Unexpected field."}, status=400)
    action = payload.get("action")
    if action == "delete":
        row.delete()
        return JsonResponse({"deleted": True})
    if action != "rename":
        return JsonResponse({"error": "Invalid action."}, status=400)
    name = _clean_text(payload.get("name"), MAX_NAME, required=True)
    if name is None:
        return JsonResponse({"error": "A name of 1 to 64 characters is required."}, status=400)
    row.name = name
    row.save(update_fields=["name", "updated_at"])
    return JsonResponse({"search": _serialize_search(row)})


@never_cache
@require_POST
def library_prune(request):
    """Remove stale saved references for the signed-in member after a chat, agent, file, or dashboard is deleted."""
    member, err = _member_or_error(request)
    if err:
        return err
    payload, err = _parse_json(request)
    if err:
        return err
    kind = payload.get("kind")
    base = SavedItem.objects.filter(
        organization_id=member.organization_id,
        membership=member,
    )

    if kind == "chat":
        if set(payload) != {"kind", "conversation"}:
            return JsonResponse({"error": "Unexpected field."}, status=400)
        conversation = _clean_uuid(payload.get("conversation"))
        if not conversation:
            return JsonResponse({"error": "Invalid conversation ID."}, status=400)
        ids = [
            row.id for row in base.filter(kind__in=(SavedItem.KIND_CHAT, SavedItem.KIND_MESSAGE))
            if isinstance(row.metadata, dict) and row.metadata.get("conversation") == conversation
        ]
        removed, _ = base.filter(id__in=ids).delete()
        return JsonResponse({"removed": removed})

    if kind == "bot":
        if set(payload) != {"kind", "bot"}:
            return JsonResponse({"error": "Unexpected field."}, status=400)
        bot = _clean_uuid(payload.get("bot"))
        if not bot:
            return JsonResponse({"error": "Invalid agent ID."}, status=400)
        ids = [
            row.id for row in base.filter(kind__in=(SavedItem.KIND_CHAT, SavedItem.KIND_MESSAGE))
            if isinstance(row.metadata, dict) and row.metadata.get("bot") == bot
        ]
        removed, _ = base.filter(id__in=ids).delete()
        return JsonResponse({"removed": removed})

    if kind == "file":
        if set(payload) != {"kind", "path"}:
            return JsonResponse({"error": "Unexpected field."}, status=400)
        path = _clean_path(payload.get("path"))
        if not path:
            return JsonResponse({"error": "Invalid file path."}, status=400)
        prefix = path + "/"
        ids = [
            row.id for row in base.filter(kind__in=(SavedItem.KIND_FILE, SavedItem.KIND_DASHBOARD))
            if isinstance(row.metadata, dict)
            and isinstance(row.metadata.get("path"), str)
            and (row.metadata["path"] == path or row.metadata["path"].startswith(prefix))
        ]
        removed, _ = base.filter(id__in=ids).delete()
        return JsonResponse({"removed": removed})

    if kind == "dashboard":
        has_page = "page_id" in payload
        has_app = "app_id" in payload
        if sum((has_page, has_app)) != 1 or not set(payload).issubset({"kind", "page_id", "app_id"}):
            return JsonResponse({"error": "Provide either page_id or app_id."}, status=400)
        key = "page_id" if has_page else "app_id"
        target = _clean_uuid(payload.get(key))
        if not target:
            return JsonResponse({"error": f"Invalid {key}."}, status=400)
        ids = [
            row.id for row in base.filter(kind=SavedItem.KIND_DASHBOARD)
            if isinstance(row.metadata, dict) and row.metadata.get(key) == target
        ]
        removed, _ = base.filter(id__in=ids).delete()
        return JsonResponse({"removed": removed})

    return JsonResponse({"error": "Invalid prune kind."}, status=400)


__all__ = [
    "library_list",
    "library_items",
    "library_item_detail",
    "library_collections",
    "library_collection_detail",
    "library_searches",
    "library_search_detail",
    "library_prune",
]

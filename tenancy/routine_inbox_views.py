"""Member-scoped Routine Inbox read and archive state views.

Each row records read and archive timestamps for a scheduled routine turn id
belonging to the signed-in member's organization and membership. Updating or
archiving a row never alters or deletes conversation history or activity records.
These checks are application guards.
"""
import json
import re

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import RoutineInboxState
from .views import selected

MAX_BODY = 16 * 1024
MAX_BATCH = 100
MAX_STATES = 2000
VALID_ACTIONS = ("mark_read", "mark_unread", "archive", "unarchive")
UUID_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")


def _member_or_error(request):
    if not request.user.is_authenticated:
        return None, JsonResponse({"error": "Sign in required."}, status=401)
    member = selected(request)
    if member is None:
        return None, JsonResponse({"error": "No active company membership."}, status=404)
    return member, None


def _clean_uuid(value):
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized if UUID_RE.fullmatch(normalized) else None


def _serialize_state(row):
    return {
        "schedule_id": str(row.schedule_id),
        "read": row.read_at is not None,
        "archived": row.archived_at is not None,
        "read_at": row.read_at.isoformat() if row.read_at is not None else None,
        "archived_at": row.archived_at.isoformat() if row.archived_at is not None else None,
    }


def _trim_states(member):
    excess_ids = list(
        RoutineInboxState.objects.filter(
            organization_id=member.organization_id,
            membership=member,
        )
        .order_by("-updated_at", "-id")
        .values_list("id", flat=True)[MAX_STATES:]
    )
    if excess_ids:
        RoutineInboxState.objects.filter(
            organization_id=member.organization_id,
            membership=member,
            id__in=excess_ids,
        ).delete()


@never_cache
@require_http_methods(["GET", "POST"])
def routine_inbox(request):
    """Return or update the signed-in member's Routine Inbox read/archive state."""
    member, err = _member_or_error(request)
    if err:
        return err

    if request.method == "GET":
        rows = RoutineInboxState.objects.filter(
            organization_id=member.organization_id,
            membership=member,
        ).order_by("-updated_at")[:MAX_STATES]
        return JsonResponse({"states": {str(row.message_id): _serialize_state(row) for row in rows}})

    if len(request.body) > MAX_BODY:
        return JsonResponse({"error": "Request body is too large."}, status=400)
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON body."}, status=400)
    if not isinstance(payload, dict) or set(payload) != {"action", "entries"}:
        return JsonResponse({"error": "Expected action and entries."}, status=400)
    action = payload.get("action")
    if action not in VALID_ACTIONS:
        return JsonResponse({"error": "Invalid action."}, status=400)
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list) or not 1 <= len(raw_entries) <= MAX_BATCH:
        return JsonResponse({"error": f"Provide 1 to {MAX_BATCH} entries."}, status=400)

    cleaned = []
    seen = set()
    for entry in raw_entries:
        if not isinstance(entry, dict) or set(entry) != {"schedule_id", "message_id"}:
            return JsonResponse({"error": "Each entry must name schedule_id and message_id."}, status=400)
        schedule_id = _clean_uuid(entry.get("schedule_id"))
        message_id = _clean_uuid(entry.get("message_id"))
        if not schedule_id or not message_id:
            return JsonResponse({"error": "Invalid schedule_id or message_id."}, status=400)
        if message_id in seen:
            continue
        seen.add(message_id)
        cleaned.append((schedule_id, message_id))

    now = timezone.now()
    updated = {}
    with transaction.atomic():
        existing = {
            str(row.message_id): row
            for row in RoutineInboxState.objects.select_for_update().filter(
                organization_id=member.organization_id,
                membership=member,
                message_id__in=[msg_id for _, msg_id in cleaned],
            )
        }
        for schedule_id, message_id in cleaned:
            row = existing.get(message_id)
            if row is None:
                row = RoutineInboxState(
                    organization_id=member.organization_id,
                    membership=member,
                    schedule_id=schedule_id,
                    message_id=message_id,
                )
            else:
                row.schedule_id = schedule_id
            if action == "mark_read":
                row.read_at = now
            elif action == "mark_unread":
                row.read_at = None
            elif action == "archive":
                row.archived_at = now
                if row.read_at is None:
                    row.read_at = now
            elif action == "unarchive":
                row.archived_at = None
            row.save()
            updated[message_id] = _serialize_state(row)
        _trim_states(member)

    return JsonResponse({"states": updated})


__all__ = ["routine_inbox"]

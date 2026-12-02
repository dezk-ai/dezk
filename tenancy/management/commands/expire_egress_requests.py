"""Expire overdue pending egress access requests (ADR 0120)."""

from django.core.management.base import BaseCommand, CommandError
from django.core.exceptions import ValidationError

from tenancy.egress_requests import expire


class Command(BaseCommand):
    help = "Mark pending egress access requests past their seven-day lifetime expired."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, limit, **options):
        try:
            count = expire(limit=limit)
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages)) from exc
        self.stdout.write(f"expired {count}")

from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from execution.service import ExecError, decide_request


class Command(BaseCommand):
    help = "Approve or reject a pending trade request (owner only)."

    def add_arguments(self, parser):
        parser.add_argument("--user", required=True)
        parser.add_argument("--id", type=int, required=True)
        parser.add_argument("--note", default="")
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--approve", action="store_true")
        group.add_argument("--reject", action="store_true")

    def handle(self, *args, **o):
        actor = User.objects.filter(username=o["user"]).first()
        if actor is None:
            raise CommandError("Unknown user.")
        try:
            req = decide_request(o["id"], actor, o["approve"], o["note"])
        except ExecError as exc:
            raise CommandError(str(exc))
        self.stdout.write(f"Request {req.pk}: {req.status}. {req.detail}")
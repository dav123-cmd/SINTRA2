from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from execution.service import ExecError, get_settings, update_settings


class Command(BaseCommand):
    help = "Change execution settings (owner only, note required)."

    def add_arguments(self, parser):
        parser.add_argument("--user", required=True)
        parser.add_argument("--note", required=True)
        parser.add_argument("--mode", choices=["off", "approval", "auto_paper"])
        parser.add_argument("--emergency-policy", choices=["hold", "close_all"])
        parser.add_argument("--approval-minutes", type=int)
        parser.add_argument("--max-auto-per-hour", type=int)
        parser.add_argument("--confirm-auto", action="store_true",
                            help="Required to enable automatic paper execution")

    def handle(self, *args, **o):
        actor = User.objects.filter(username=o["user"]).first()
        if actor is None:
            raise CommandError("Unknown user.")
        names = {"mode": "mode", "emergency_policy": "emergency_policy",
                 "approval_minutes": "approval_window_minutes",
                 "max_auto_per_hour": "max_auto_orders_per_hour"}
        changes = {field: o[opt] for opt, field in names.items() if o.get(opt) is not None}
        before = get_settings()
        old = {k: getattr(before, k) for k in changes}
        try:
            s = update_settings(actor, changes, o["note"], o["confirm_auto"])
        except ExecError as exc:
            raise CommandError(str(exc))
        for k in changes:
            self.stdout.write(f"{k}: {old[k]} -> {getattr(s, k)}")
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from risk.service import RiskError, get_settings, update_settings


def parse(v):
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    for cast in (int, float):
        try:
            return cast(v)
        except ValueError:
            pass
    raise CommandError(f"Cannot read value: {v}")


class Command(BaseCommand):
    help = "Change risk settings (owner only, note required, hard limits enforced)."

    def add_arguments(self, parser):
        parser.add_argument("--user", required=True)
        parser.add_argument("--note", required=True)
        parser.add_argument("changes", nargs="+", help="field=value pairs")

    def handle(self, *args, **o):
        actor = User.objects.filter(username=o["user"]).first()
        if actor is None:
            raise CommandError("Unknown user.")
        changes = {}
        for item in o["changes"]:
            if "=" not in item:
                raise CommandError(f"Use field=value, got: {item}")
            k, v = item.split("=", 1)
            changes[k.strip()] = parse(v.strip())
        before = get_settings()
        old = {k: getattr(before, k) for k in changes if hasattr(before, k)}
        try:
            s = update_settings(actor, changes, o["note"])
        except RiskError as exc:
            raise CommandError(str(exc))
        for k in changes:
            self.stdout.write(f"{k}: {old.get(k)} -> {getattr(s, k)}")
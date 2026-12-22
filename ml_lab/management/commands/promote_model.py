from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from ml_lab.registry import RegistryError, transition


class Command(BaseCommand):
    help = "Move a model version to its next stage (owner only)."

    def add_arguments(self, parser):
        parser.add_argument("--id", type=int, required=True)
        parser.add_argument("--to", required=True)
        parser.add_argument("--user", required=True, help="Owner username")
        parser.add_argument("--note", required=True)
        parser.add_argument("--replace", action="store_true",
                            help="Retire the current production version")

    def handle(self, *args, **o):
        actor = User.objects.filter(username=o["user"]).first()
        if actor is None:
            raise CommandError("Unknown user.")
        try:
            mv = transition(o["id"], o["to"], actor, o["note"], o["replace"])
        except RegistryError as exc:
            raise CommandError(str(exc))
        except Exception as exc:
            raise CommandError(f"Failed: {exc}")
        self.stdout.write(f"{mv} is now {mv.stage}.")
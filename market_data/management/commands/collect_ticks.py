
import asyncio
import json
from decimal import Decimal

import websockets

from channels.layers import get_channel_layer
from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import ServiceStatus
from market_data.models import ConnectionEvent, Tick


WS_URL = "wss://ws.derivws.com/websockets/v3?app_id={app_id}"


@sync_to_async
def save_ticks(rows):
    Tick.objects.bulk_create(rows, ignore_conflicts=True)


@sync_to_async
def log_event(kind, detail=""):
    ConnectionEvent.objects.create(
        kind=kind,
        detail=detail[:300]
    )


@sync_to_async
def set_status(state, detail=""):
    ServiceStatus.objects.update_or_create(
        name="market_data",
        defaults={
            "state": state,
            "detail": detail[:300],
            "last_heartbeat": timezone.now(),
        },
    )


class Command(BaseCommand):
    help = "Collect live ticks from Deriv (read-only, no account token needed)."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", default="frxEURUSD")
        parser.add_argument("--app-id", default="1089")

    def handle(self, *args, **opts):
        try:
            asyncio.run(
                self.run(
                    opts["symbol"],
                    opts["app_id"]
                )
            )
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Stopped."))

    async def run(self, symbol, app_id):

        # Initialize Django Channels layer
        layer = get_channel_layer()

        backoff = 1

        while True:
            try:
                async with websockets.connect(
                    WS_URL.format(app_id=app_id),
                    ping_interval=20
                ) as ws:

                    await ws.send(
                        json.dumps({
                            "ticks": symbol,
                            "subscribe": 1
                        })
                    )

                    await log_event("connected", symbol)

                    await set_status(
                        "operational",
                        f"Streaming {symbol}"
                    )

                    backoff = 1
                    buffer = []

                    last_flush = asyncio.get_running_loop().time()

                    async for raw in ws:

                        msg = json.loads(raw)

                        if "error" in msg:
                            await log_event(
                                "error",
                                msg["error"].get("message", "")
                            )
                            continue

                        t = msg.get("tick")

                        if not t:
                            continue

                        # Create and buffer tick for database storage
                        buffer.append(
                            Tick(
                                symbol=symbol,
                                epoch=t["epoch"],
                                bid=Decimal(str(t["bid"])),
                                ask=Decimal(str(t["ask"])),
                                quote=Decimal(str(t["quote"]))
                            )
                        )

                        # Broadcast live tick through Django Channels
                        try:
                            await layer.group_send(
                                f"ticks_{symbol}",
                                {
                                    "type": "tick.message",
                                    "data": {
                                        "symbol": symbol,
                                        "epoch": t["epoch"],
                                        "bid": t["bid"],
                                        "ask": t["ask"],
                                    },
                                }
                            )
                        except Exception as exc:
                            # Broadcasting failure should not stop tick collection
                            await log_event(
                                "broadcast_error",
                                str(exc)
                            )

                        # Flush buffered ticks to the database
                        now = asyncio.get_running_loop().time()

                        if len(buffer) >= 20 or now - last_flush >= 2:

                            await save_ticks(buffer)

                            await set_status(
                                "operational",
                                f"Streaming {symbol}"
                            )

                            buffer = []
                            last_flush = now

            except Exception as exc:

                await log_event(
                    "disconnected",
                    str(exc)
                )

                await set_status(
                    "disconnected",
                    str(exc)
                )

                await asyncio.sleep(backoff)

                backoff = min(backoff * 2, 60)

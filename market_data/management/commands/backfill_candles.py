import asyncio
import json
from decimal import Decimal
from wsgiref import headers

import websockets
from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand

from market_data.models import Candle

WS_URL = "wss://api.derivws.com/trading/v1/options/ws/public"


GRANULARITY = {
    "M1": 60, "M5": 300, "M15": 900, "M30": 1800,
    "H1": 3600, "H4": 14400, "D1": 86400,
}


@sync_to_async
def save_candles(rows):
    Candle.objects.bulk_create(rows, ignore_conflicts=True)


class Command(BaseCommand):
    help = "Backfill historical candles from Deriv (read-only)."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", default="frxEURUSD")
        parser.add_argument("--app-id", default="1089")
        parser.add_argument("--timeframes", nargs="*", default=list(GRANULARITY))
        parser.add_argument("--pages", type=int, default=3,
                            help="Pages of 5000 candles per timeframe")

    def handle(self, *args, **opts):
        asyncio.run(self.run(opts))

    async def request(self, ws, payload):
        await ws.send(json.dumps(payload))
        return json.loads(await ws.recv())

    async def run(self, opts):
        symbol = opts["symbol"]
        url = WS_URL.format(app_id=opts["app_id"])
        header={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"}
        async with websockets.connect(
            url,
            origin="https://app.deriv.com",
            additional_headers=header,
        ) as ws:
            for tf in opts["timeframes"]:
                end = "latest"
                total = 0
                for _ in range(opts["pages"]):
                    msg = await self.request(ws, {
                        "ticks_history": symbol,
                        "style": "candles",
                        "granularity": GRANULARITY[tf],
                        "count": 5000,
                        "end": end,
                    })
                    if "error" in msg:
                        self.stderr.write(f"{tf}: {msg['error'].get('message')}")
                        break
                    candles = msg.get("candles", [])
                    if not candles:
                        break
                    # The newest candle may still be forming: never store it.
                    if end == "latest":
                        candles = candles[:-1]
                    rows = [
                        Candle(
                            symbol=symbol, timeframe=tf, open_time=c["epoch"],
                            open=Decimal(str(c["open"])), high=Decimal(str(c["high"])),
                            low=Decimal(str(c["low"])), close=Decimal(str(c["close"])),
                            source="deriv",
                        )
                        for c in candles
                    ]
                    await save_candles(rows)
                    total += len(rows)
                    end = candles[0]["epoch"] - 1
                self.stdout.write(f"{tf}: processed {total} candles")
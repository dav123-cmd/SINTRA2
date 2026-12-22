from channels.generic.websocket import AsyncJsonWebsocketConsumer

from .constants import ALLOWED_SYMBOLS


class TickConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        user = self.scope["user"]
        symbol = self.scope["url_route"]["kwargs"]["symbol"]
        if not user.is_authenticated or symbol not in ALLOWED_SYMBOLS:
            await self.close()
            return
        self.group = f"ticks_{symbol}"
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def tick_message(self, event):
        await self.send_json(event["data"])
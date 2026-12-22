import time
from decimal import Decimal
from risk.engine import slippage_ok
from django.db import transaction
from django.utils import timezone

from market_data.models import Tick

from .base import BaseBroker, TradeBlocked
from .gate import audit, check_can_trade
from .models import Order, Position

CONTRACT_SIZE = Decimal("100000")
MAX_TICK_AGE_SECONDS = 30


class PaperBroker(BaseBroker):
    """Simulated fills at the latest real bid/ask. Never touches real money."""
    name = "paper"
    is_paper = True

    def _latest_tick(self, symbol):
        tick = Tick.objects.filter(symbol=symbol).order_by("-epoch").first()
        if not tick:
            raise TradeBlocked("No market data available.")
        if time.time() - tick.epoch > MAX_TICK_AGE_SECONDS:
            raise TradeBlocked("Market data is stale; refusing to fill.")
        return tick

    @transaction.atomic
    def submit_market_order(self, user, symbol, side, volume,
                            stop_loss=None, take_profit=None, origin="manual",
                            reference_price=None, max_slippage_pips=None):
        if side not in ("buy", "sell"):
            raise TradeBlocked("Side must be buy or sell.")
        volume = Decimal(str(volume))
        check_can_trade(user, True, volume)
        tick = self._latest_tick(symbol)
        price = tick.ask if side == "buy" else tick.bid
        if reference_price is not None and max_slippage_pips is not None:
            ok, pips = slippage_ok(symbol, side, float(reference_price), float(price),
                                   max_slippage_pips)
            if not ok:
                raise TradeBlocked(
                    f"Slippage {pips} pips exceeds the {max_slippage_pips} pip limit.")
        order = Order.objects.create(
            broker=self.name, is_paper=True, symbol=symbol, side=side,
            volume=volume, stop_loss=stop_loss, take_profit=take_profit,
            status=Order.Status.FILLED, origin=origin, fill_price=price,
            created_by=user, filled_at=timezone.now(),
        )
        position = Position.objects.create(
            order=order, is_paper=True, symbol=symbol, side=side, volume=volume,
            open_price=price, stop_loss=stop_loss, take_profit=take_profit,
            origin=origin,
        )
        audit(user, "paper_order_filled", f"order:{order.pk}", price=str(price))
        return position

    @transaction.atomic
    def close_position(self, user, position):
        if position.status != Position.Status.OPEN or not position.is_paper:
            raise TradeBlocked("Only open paper positions can be closed here.")
        tick = self._latest_tick(position.symbol)
        price = tick.bid if position.side == "buy" else tick.ask
        direction = 1 if position.side == "buy" else -1
        pnl = (price - position.open_price) * direction * position.volume * CONTRACT_SIZE
        position.status = Position.Status.CLOSED
        position.close_price = price
        position.closed_at = timezone.now()
        position.realized_pnl = pnl.quantize(Decimal("0.01"))
        position.save()
        audit(user, "paper_position_closed", f"position:{position.pk}",
              pnl=str(position.realized_pnl))
        return position

    def get_open_positions(self):
        return Position.objects.filter(is_paper=True, status=Position.Status.OPEN)
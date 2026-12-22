from abc import ABC, abstractmethod


class TradeBlocked(Exception):
    """Raised when a safety gate refuses a trade."""


class BrokerNotImplemented(Exception):
    pass


class BaseBroker(ABC):
    name = "base"
    is_paper = True

    @abstractmethod
    def submit_market_order(self, user, symbol, side, volume,
                            stop_loss=None, take_profit=None, origin="manual"):
        ...

    @abstractmethod
    def close_position(self, user, position):
        ...

    @abstractmethod
    def get_open_positions(self):
        ...
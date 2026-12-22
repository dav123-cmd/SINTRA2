from .base import BaseBroker, BrokerNotImplemented


class DerivBroker(BaseBroker):
    """Live adapter placeholder. Does not trade."""
    name = "deriv"
    is_paper = False

    def submit_market_order(self, *args, **kwargs):
        raise BrokerNotImplemented("Live order submission is not implemented yet.")

    def close_position(self, *args, **kwargs):
        raise BrokerNotImplemented("Live position closing is not implemented yet.")

    def get_open_positions(self):
        raise BrokerNotImplemented("Live position sync is not implemented yet.")
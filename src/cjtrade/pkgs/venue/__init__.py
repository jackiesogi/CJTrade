"""Exchange rules: whether an order is acceptable, and how a request splits into orders.

The one place these are answered; ArenaX, the CJTrade engine, the one-shot
backtest and every broker adapter call ``rules_for(product)``.
"""
from cjtrade.pkgs.venue.rules import aggregate_status
from cjtrade.pkgs.venue.rules import LOT_CHOICES
from cjtrade.pkgs.venue.rules import OrderSlice
from cjtrade.pkgs.venue.rules import rules_for
from cjtrade.pkgs.venue.rules import VenueRules

__all__ = ["aggregate_status", "LOT_CHOICES", "OrderSlice", "rules_for", "VenueRules"]

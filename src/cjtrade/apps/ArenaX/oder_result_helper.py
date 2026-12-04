from cjtrade.pkgs.models.order import *

def REJECTED_ORDER_NOT_SUFFICIENT_BALANCE(order, msg="Order rejected due to insufficient balance.", metadata=None):
    return OrderResult(
        status=OrderStatus.REJECTED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

def REJECTED_ORDER_NOT_SUFFICIENT_STOCK(order, msg="Order rejected due to insufficient stock.", metadata=None):
    return OrderResult(
        status=OrderStatus.REJECTED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

def REJECTED_ORDER_EXCEED_TRADING_LIMIT(order, msg="Order rejected due to exceeding trading limit.", metadata=None):
    return OrderResult(
        status=OrderStatus.REJECTED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

def REJECTED_ORDER_NOT_FOUND_FOR_COMMIT(order_id, msg="Specified order id not found for commit.", metadata=None):
    return OrderResult(
        status=OrderStatus.REJECTED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order_id
    )

def REJECTED_ORDER_NOT_FOUND_FOR_CANCEL(order_id, msg="Specified order id not found for cancel.", metadata=None):
    return OrderResult(
        status=OrderStatus.REJECTED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order_id
    )

def REJECTED_ORDER_HAS_BEEN_FILLED(order, msg="Order cannot be cancelled because it has already been filled.", metadata=None):
    return OrderResult(
        status=OrderStatus.REJECTED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

def REJECTED_ORDER_WITHIN_10_PERCENT_PRICE(order, msg="Order rejected due to invalid price (must within ±10%).", metadata=None):
    return OrderResult(
        status=OrderStatus.REJECTED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

def REJECTED_ORDER_NEGATIVE_PRICE(order, msg="Order rejected due to invalid price (must be positive).", metadata=None):
    return OrderResult(
        status=OrderStatus.REJECTED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

def REJECTED_ORDER_NEGATIVE_QUANTITY(order, msg="Order rejected due to invalid quantity (must be positive).", metadata=None):
    return OrderResult(
        status=OrderStatus.REJECTED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

####################  Standard Order Results (start)  ####################

def PLACED_ORDER_STANDARD(order, msg="Order placed successfully.", metadata=None):
    return OrderResult(
        status=OrderStatus.PLACED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

def COMMITTED_ORDER_STANDARD(order, msg="Order committed successfully.", metadata=None):
    return OrderResult(
        status=OrderStatus.COMMITTED_WAIT_MATCHING,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

def CANCELLED_ORDER_STANDARD(order, msg="Order cancelled successfully.", metadata=None):
    return OrderResult(
        status=OrderStatus.CANCELLED,
        message=msg,
        metadata=dict(metadata or {}),
        linked_order=order.id
    )

####################  Standard Order Results (end)  ####################

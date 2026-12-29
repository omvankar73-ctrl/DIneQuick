from django.core.exceptions import PermissionDenied
from django.db import transaction

from .models import Notification, Order, OrderStatusHistory, RestaurantManagerProfile
from .permissions import user_role


class InvalidOrderTransition(ValueError):
    """Raised when an actor asks to move an order to an invalid state."""


STATUS_TRANSITIONS = {
    Order.Status.PENDING: {
        Order.Status.CONFIRMED, Order.Status.CANCELLED, Order.Status.REJECTED,
    },
    Order.Status.CONFIRMED: {Order.Status.PREPARING, Order.Status.CANCELLED},
    Order.Status.PREPARING: {Order.Status.READY_FOR_PICKUP},
    Order.Status.READY_FOR_PICKUP: {Order.Status.OUT_FOR_DELIVERY},
    Order.Status.OUT_FOR_DELIVERY: {Order.Status.DELIVERED},
    Order.Status.DELIVERED: set(),
    Order.Status.CANCELLED: set(),
    Order.Status.REJECTED: set(),
}

CUSTOMER_CANCELLABLE_STATUSES = {Order.Status.PENDING, Order.Status.CONFIRMED}

STATUS_NOTIFICATION_KINDS = {
    Order.Status.CONFIRMED: Notification.Kind.ORDER_CONFIRMED,
    Order.Status.PREPARING: Notification.Kind.ORDER_PREPARING,
    Order.Status.READY_FOR_PICKUP: Notification.Kind.ORDER_READY,
    Order.Status.OUT_FOR_DELIVERY: Notification.Kind.ORDER_OUT_FOR_DELIVERY,
    Order.Status.DELIVERED: Notification.Kind.ORDER_DELIVERED,
    Order.Status.CANCELLED: Notification.Kind.ORDER_CANCELLED,
    Order.Status.REJECTED: Notification.Kind.ORDER_REJECTED,
}


def transition_order(*, order_id, actor, new_status, reason=''):
    if new_status not in Order.Status.values:
        raise InvalidOrderTransition('Choose a valid order status.')

    with transaction.atomic():
        order = Order.objects.select_for_update().select_related('customer', 'restaurant').get(pk=order_id)
        role = user_role(actor)
        reason = (reason or '').strip()

        if role == 'customer':
            if order.customer_id != actor.pk:
                raise PermissionDenied('You can only change your own orders.')
            if new_status != Order.Status.CANCELLED:
                raise PermissionDenied('Customers can only cancel eligible orders.')
            if order.status not in CUSTOMER_CANCELLABLE_STATUSES:
                raise InvalidOrderTransition('This order can no longer be cancelled.')
        elif role == 'restaurant_manager':
            manager = RestaurantManagerProfile.objects.select_related('restaurant').get(
                user=actor, is_active=True,
            )
            if manager.restaurant_id != order.restaurant_id:
                raise PermissionDenied('This order belongs to another restaurant.')
            if new_status == Order.Status.REJECTED and not reason:
                raise InvalidOrderTransition('Enter a reason before rejecting this order.')
            if new_status == Order.Status.CANCELLED:
                raise PermissionDenied('Managers cannot cancel customer orders.')
        else:
            raise PermissionDenied('Only the order customer or assigned restaurant manager can change this order.')

        if new_status not in STATUS_TRANSITIONS.get(order.status, set()):
            raise InvalidOrderTransition(f'An order cannot move from {order.status} to {new_status}.')

        previous_status = order.status
        order.status = new_status
        order.save(update_fields=('status', 'updated_at'))
        OrderStatusHistory.objects.create(
            order=order,
            previous_status=previous_status,
            status=new_status,
            changed_by=actor,
            reason=reason,
        )

        kind = STATUS_NOTIFICATION_KINDS[new_status]
        label = order.get_status_display()
        message = f'Order {order.order_number} is now {label}.'
        if reason:
            message = f'{message} Reason: {reason}'
        Notification.objects.get_or_create(
            recipient=order.customer,
            order=order,
            kind=kind,
            defaults={'title': f'Order {label.lower()}', 'message': message},
        )

        if new_status == Order.Status.CANCELLED:
            manager = RestaurantManagerProfile.objects.filter(
                restaurant_id=order.restaurant_id, is_active=True,
            ).select_related('user').first()
            if manager:
                Notification.objects.get_or_create(
                    recipient=manager.user,
                    order=order,
                    kind=kind,
                    defaults={'title': 'Order cancelled', 'message': message},
                )

    return order


def notify_manager_of_new_order(order):
    manager = RestaurantManagerProfile.objects.filter(
        restaurant_id=order.restaurant_id, is_active=True,
    ).select_related('user').first()
    if not manager:
        return None
    notification, _ = Notification.objects.get_or_create(
        recipient=manager.user,
        order=order,
        kind=Notification.Kind.ORDER_PLACED,
        defaults={
            'title': 'New order received',
            'message': f'Order {order.order_number} is waiting for your review.',
        },
    )
    return notification

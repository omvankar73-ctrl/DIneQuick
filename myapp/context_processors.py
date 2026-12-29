from .permissions import user_role
from .models import CartItem
from django.db.models import Sum
from .models import Notification


def account_role(request):
    role = user_role(request.user)
    cart_count = 0
    if role == 'customer':
        cart_count = CartItem.objects.filter(cart__customer=request.user).aggregate(total=Sum('quantity'))['total'] or 0
    unread_notification_count = (
        Notification.objects.filter(recipient=request.user, is_read=False).count()
        if request.user.is_authenticated else 0
    )
    return {
        'user_role': role,
        'cart_count': cart_count,
        'unread_notification_count': unread_notification_count,
    }

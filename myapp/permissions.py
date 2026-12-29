from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404

from .models import Restaurant, RestaurantManagerProfile


def user_role(user):
    if not user.is_authenticated:
        return 'anonymous'
    if user.is_superuser:
        return 'platform_admin'
    manager = RestaurantManagerProfile.objects.filter(user_id=user.pk).values('is_active').first()
    if manager:
        return 'restaurant_manager' if manager['is_active'] else 'inactive_manager'
    return 'customer'


def customer_required(view_func):
    @login_required(login_url='myapp:login')
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if user_role(request.user) != 'customer':
            raise PermissionDenied('This page is available to customer accounts only.')
        return view_func(request, *args, **kwargs)

    return wrapped


def manager_required(view_func):
    @login_required(login_url='myapp:login')
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if user_role(request.user) != 'restaurant_manager':
            raise PermissionDenied('An active restaurant manager account is required.')
        return view_func(request, *args, **kwargs)

    return wrapped


def platform_admin_required(view_func):
    @login_required(login_url='myapp:login')
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if user_role(request.user) != 'platform_admin':
            raise PermissionDenied('Platform administrator access is required.')
        return view_func(request, *args, **kwargs)

    return wrapped


def assigned_restaurant_or_404(user, restaurant_id):
    manager = RestaurantManagerProfile.objects.select_related('restaurant').get(user=user, is_active=True)
    if manager.restaurant_id != restaurant_id:
        raise Http404
    return get_object_or_404(Restaurant, pk=restaurant_id)

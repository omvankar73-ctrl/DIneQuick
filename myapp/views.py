from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from django.conf import settings
from django.core.paginator import Paginator
from django.core.exceptions import ValidationError
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.db.models import Avg, Count, F, Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from .forms import (
    AddressForm, CustomerProfileForm, CustomerRegistrationForm, LoginForm, ManagerAssignmentForm,
    MenuCategoryForm, MenuItemManagementForm, RestaurantManagementForm, ReviewForm,
)
from .models import (
    Address, Cart, CartItem, CustomerProfile, MenuCategory, MenuItem, Order, OrderItem, Restaurant,
    Notification, OrderStatusHistory, RestaurantManagerProfile, Review,
)
from .order_workflow import InvalidOrderTransition, STATUS_TRANSITIONS, notify_manager_of_new_order, transition_order
from .permissions import (
    assigned_restaurant_or_404,
    customer_required,
    manager_required,
    platform_admin_required,
    user_role,
)


def _get_cart(customer, *, lock=False, create=False):
    carts = Cart.objects.filter(customer=customer)
    if lock:
        carts = carts.select_for_update()
    cart = carts.first()
    if cart is None and create:
        cart = Cart.objects.create(customer=customer)
    return cart


def _cart_rows(cart):
    if cart is None:
        return [], Decimal('0.00'), Decimal('0.00'), 0, Decimal('0.00'), False
    items = cart.items.select_related('menu_item', 'menu_item__restaurant', 'menu_item__category').order_by('pk')
    rows = []
    subtotal = Decimal('0.00')
    total_quantity = 0
    has_unavailable_items = False
    for cart_item in items:
        item = cart_item.menu_item
        orderable = (
            item.is_available and item.restaurant.is_active and item.restaurant.is_available
            and (item.category_id is None or item.category.is_active)
        )
        line_total = item.price * cart_item.quantity
        rows.append({
            'id': cart_item.pk, 'menu_item': item, 'quantity': cart_item.quantity,
            'line_total': line_total, 'is_available': orderable,
        })
        subtotal += line_total
        total_quantity += cart_item.quantity
        has_unavailable_items = has_unavailable_items or not orderable
    configured_fee = settings.DINEQUICK_DELIVERY_FEE
    delivery_fee = configured_fee if rows else Decimal('0.00')
    return rows, subtotal, delivery_fee, total_quantity, subtotal + delivery_fee, has_unavailable_items


def _checkout_context(request, cart, *, error='', selected_address=None, checkout_token=None):
    rows, subtotal, delivery_fee, total_quantity, total, has_unavailable_items = _cart_rows(cart)
    addresses = Address.objects.filter(customer=request.user)
    if selected_address is None:
        selected_address = addresses.filter(is_default=True).first()
    return {
        'cart_items': rows, 'subtotal': subtotal, 'delivery_fee': delivery_fee,
        'total_quantity': total_quantity, 'total': total, 'addresses': addresses,
        'selected_address': selected_address, 'error': error,
        'has_unavailable_items': has_unavailable_items,
        'checkout_token': checkout_token or uuid4(),
    }


def home(request):
    restaurants = Restaurant.objects.filter(is_active=True, is_available=True).annotate(
        average_rating=Avg('reviews__rating'), rating_count=Count('reviews', distinct=True),
    )
    featured_restaurants = restaurants.order_by('-rating_count', '-average_rating', 'name')[:3]
    featured_ids = [restaurant.pk for restaurant in featured_restaurants]
    recommended_restaurants = restaurants.exclude(pk__in=featured_ids).order_by(
        '-average_rating', 'name',
    )[:3]
    available_items = MenuItem.objects.filter(
        is_available=True, restaurant__is_active=True, restaurant__is_available=True,
    ).filter(Q(category__is_active=True) | Q(category__isnull=True)).select_related(
        'restaurant', 'category',
    )
    popular_items = available_items.annotate(order_count=Count('order_items', distinct=True)).order_by(
        '-order_count', 'name',
    )[:6]
    cuisines = Restaurant.objects.filter(is_active=True, is_available=True).order_by(
        'cuisine',
    ).values_list('cuisine', flat=True).distinct()
    hero_item = available_items.exclude(image='').order_by('name').first()
    hero_restaurant = None if hero_item else restaurants.exclude(image='').order_by('name').first()
    return render(request, 'index.html', {
        'featured_restaurants': featured_restaurants,
        'recommended_restaurants': recommended_restaurants,
        'featured_items': popular_items,
        'has_order_data': OrderItem.objects.filter(menu_item__isnull=False).exists(),
        'cuisines': cuisines,
        'rating_data_exists': Review.objects.exists(),
        'hero_item': hero_item,
        'hero_restaurant': hero_restaurant,
    })


def about(request):
    return render(request, 'about.html')


def restaurants(request):
    queryset = Restaurant.objects.filter(is_active=True).annotate(
        average_rating=Avg('reviews__rating'), rating_count=Count('reviews', distinct=True),
    )
    search = request.GET.get('q', '').strip()
    cuisine = request.GET.get('cuisine', '').strip()
    availability = request.GET.get('availability', '').strip()
    rating_data_exists = Review.objects.exists()
    min_rating = request.GET.get('min_rating', '').strip()
    try:
        minimum_rating = float(min_rating)
        if not 1 <= minimum_rating <= 5:
            minimum_rating = None
    except (TypeError, ValueError):
        minimum_rating = None
    if search:
        queryset = queryset.filter(
            Q(name__icontains=search) | Q(cuisine__icontains=search) | Q(city__icontains=search)
            | Q(menu_items__name__icontains=search)
        )
    if cuisine:
        queryset = queryset.filter(cuisine__iexact=cuisine)
    if availability == 'available':
        queryset = queryset.filter(is_available=True)
    elif availability == 'unavailable':
        queryset = queryset.filter(is_available=False)
    if minimum_rating is not None and rating_data_exists:
        queryset = queryset.filter(average_rating__gte=minimum_rating, rating_count__gt=0)
    sort = request.GET.get('sort', 'name').strip()
    if sort == 'rating' and rating_data_exists:
        queryset = queryset.order_by(F('average_rating').desc(nulls_last=True), 'name')
    elif sort == 'newest':
        queryset = queryset.order_by('-created_at', 'name')
    else:
        sort = 'name'
        queryset = queryset.order_by('name')
    queryset = queryset.distinct()
    paginator = Paginator(queryset, 9)
    page_obj = paginator.get_page(request.GET.get('page'))
    preserved = request.GET.copy()
    preserved.pop('page', None)
    querystring = preserved.urlencode()
    return render(request, 'restaurants.html', {
        'restaurants': page_obj.object_list, 'page_obj': page_obj, 'paginator': paginator,
        'querystring': querystring, 'search': search, 'selected_cuisine': cuisine,
        'availability': availability, 'min_rating': min_rating if minimum_rating is not None else '',
        'sort': sort, 'rating_data_exists': rating_data_exists,
        'cuisines': Restaurant.objects.filter(is_active=True).order_by('cuisine').values_list(
            'cuisine', flat=True,
        ).distinct(),
    })


def restaurant_detail(request, restaurant_id):
    restaurant = get_object_or_404(
        Restaurant.objects.annotate(average_rating=Avg('reviews__rating'), rating_count=Count('reviews', distinct=True)),
        pk=restaurant_id, is_active=True,
    )
    visible_items = restaurant.menu_items.none()
    if restaurant.is_available:
        visible_items = restaurant.menu_items.select_related('category')
    categories = restaurant.categories.filter(is_active=True, menu_items__isnull=False).distinct()
    existing_review = None
    can_review = False
    if request.user.is_authenticated and user_role(request.user) == 'customer':
        existing_review = Review.objects.filter(customer=request.user, restaurant=restaurant).first()
        can_review = not existing_review and Order.objects.filter(
            customer=request.user, restaurant=restaurant, status=Order.Status.DELIVERED,
        ).exists()
    reviews = restaurant.reviews.select_related('customer').all()
    return render(request, 'restaurant_detail.html', {
        'restaurant': restaurant,
        'menu_items': visible_items.filter(Q(category__is_active=True) | Q(category__isnull=True)),
        'categories': categories,
        'reviews': reviews,
        'existing_review': existing_review,
        'can_review': can_review,
    })


@customer_required
def review_add(request, restaurant_id):
    restaurant = get_object_or_404(Restaurant, pk=restaurant_id, is_active=True)
    delivered_order = Order.objects.filter(
        customer=request.user, restaurant=restaurant, status=Order.Status.DELIVERED,
    ).order_by('-created_at').first()
    if delivered_order is None:
        messages.error(request, 'You can review a restaurant after one of your orders is delivered.')
        return redirect('myapp:restaurant_detail', restaurant_id=restaurant.pk)
    if Review.objects.filter(customer=request.user, restaurant=restaurant).exists():
        messages.info(request, 'You already reviewed this restaurant. You can edit your review below.')
        return redirect('myapp:restaurant_detail', restaurant_id=restaurant.pk)
    form = ReviewForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                review = form.save(commit=False)
                review.customer = request.user
                review.restaurant = restaurant
                review.order = delivered_order
                review.full_clean()
                review.save()
                manager = RestaurantManagerProfile.objects.filter(
                    restaurant=restaurant, is_active=True, user__is_active=True,
                ).select_related('user').first()
                if manager:
                    Notification.objects.create(
                        recipient=manager.user, order=delivered_order,
                        kind=Notification.Kind.REVIEW_RECEIVED,
                        title=f'New review for {restaurant.name}',
                        message=f'{request.user.get_username()} left a {review.rating}/5 review.',
                    )
        except (ValidationError, IntegrityError):
            form.add_error(None, 'A review could not be saved. Check your eligibility and existing review.')
        else:
            messages.success(request, 'Thanks for sharing your review.')
            return redirect('myapp:restaurant_detail', restaurant_id=restaurant.pk)
    return render(request, 'review_form.html', {
        'restaurant': restaurant, 'form': form, 'heading': 'Review this restaurant',
    })


@customer_required
def review_edit(request, review_id):
    review = get_object_or_404(
        Review.objects.select_related('restaurant', 'order'), customer=request.user,
        order__status=Order.Status.DELIVERED, pk=review_id,
    )
    form = ReviewForm(request.POST or None, instance=review)
    if request.method == 'POST' and form.is_valid():
        updated = form.save(commit=False)
        updated.full_clean()
        updated.save(update_fields=('rating', 'comment', 'updated_at'))
        messages.success(request, 'Your review was updated.')
        return redirect('myapp:restaurant_detail', restaurant_id=review.restaurant_id)
    return render(request, 'review_form.html', {
        'restaurant': review.restaurant, 'form': form, 'heading': 'Edit your review',
    })


@customer_required
@require_POST
def review_delete(request, review_id):
    review = get_object_or_404(
        Review, customer=request.user, order__status=Order.Status.DELIVERED, pk=review_id,
    )
    restaurant_id = review.restaurant_id
    review.delete()
    messages.success(request, 'Your review was deleted.')
    return redirect('myapp:restaurant_detail', restaurant_id=restaurant_id)


@login_required
def notifications(request):
    inbox = Notification.objects.filter(recipient=request.user).select_related('order', 'order__restaurant')
    return render(request, 'notifications.html', {'notifications': inbox[:50]})


@login_required
@require_POST
def notification_mark_read(request, notification_id):
    Notification.objects.filter(recipient=request.user, pk=notification_id, is_read=False).update(is_read=True)
    return redirect('myapp:notifications')


@login_required
@require_POST
def notifications_mark_all_read(request):
    Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
    return redirect('myapp:notifications')


def menu(request):
    restaurant = None
    restaurant_id = request.GET.get('restaurant')
    if restaurant_id:
        if not restaurant_id.isdecimal():
            return render(request, 'menu.html', {
                'restaurant': None, 'menu_items': MenuItem.objects.none(), 'categories': MenuCategory.objects.none(),
                'search': request.GET.get('q', '').strip(), 'selected_category': '', 'selected_dietary_type': '',
            })
        restaurant = get_object_or_404(Restaurant, pk=restaurant_id, is_active=True, is_available=True)
        menu_items = restaurant.menu_items.select_related('category').filter(
            Q(category__is_active=True) | Q(category__isnull=True)
        )
    else:
        menu_items = MenuItem.objects.filter(restaurant__is_active=True, restaurant__is_available=True).select_related(
            'category', 'restaurant'
        ).filter(Q(category__is_active=True) | Q(category__isnull=True))
    query = request.GET.get('q', '').strip()
    category_id = request.GET.get('category', '').strip()
    dietary_type = request.GET.get('dietary_type', '').strip()
    if query:
        menu_items = menu_items.filter(name__icontains=query) | menu_items.filter(description__icontains=query)
    if category_id:
        if not category_id.isdecimal():
            menu_items = menu_items.none()
        else:
            menu_items = menu_items.filter(category_id=int(category_id), category__is_active=True)
    if dietary_type in dict(MenuItem.DietaryType.choices):
        menu_items = menu_items.filter(dietary_type=dietary_type)
    categories = MenuCategory.objects.filter(is_active=True)
    if restaurant:
        categories = categories.filter(restaurant=restaurant)
    else:
        categories = categories.filter(restaurant__is_active=True, restaurant__is_available=True)
    return render(request, 'menu.html', {
        'restaurant': restaurant, 'menu_items': menu_items, 'categories': categories,
        'search': query, 'selected_category': category_id, 'selected_dietary_type': dietary_type,
    })


def food_detail(request):
    item_id = request.GET.get('food') or request.POST.get('item_id')
    food_item = get_object_or_404(MenuItem, pk=item_id, restaurant__is_active=True,
                                  restaurant__is_available=True) if item_id else None
    return render(request, 'product.html', {'food_item': food_item})


@customer_required
@require_POST
def addcart(request):
    raw_item_id = request.POST.get('item_id', '')
    if not raw_item_id.isdecimal():
        raise Http404
    item = get_object_or_404(
        MenuItem.objects.select_related('restaurant', 'category').filter(
            Q(category__is_active=True) | Q(category__isnull=True),
        ), pk=int(raw_item_id), is_available=True,
        restaurant__is_active=True, restaurant__is_available=True,
    )
    try:
        quantity = int(request.POST.get('quantity', '1'))
        if quantity < 1 or quantity > 20:
            raise ValueError
    except (ValueError, TypeError):
        return render(request, 'product.html', {'food_item': item, 'error': 'Choose a quantity from 1 to 20.'})

    with transaction.atomic():
        cart = _get_cart(request.user, lock=True, create=True)
        if cart.restaurant_id and cart.restaurant_id != item.restaurant_id and cart.items.exists():
            messages.error(
                request,
                'Your cart already contains dishes from another restaurant. Clear your cart before switching restaurants.',
            )
            return redirect('myapp:cart')
        cart_item = cart.items.filter(menu_item=item).first()
        new_quantity = quantity + (cart_item.quantity if cart_item else 0)
        if new_quantity > 20:
            messages.error(request, 'The maximum quantity for a dish is 20.')
            return redirect('myapp:cart')
        cart.restaurant = item.restaurant
        cart.save(update_fields=('restaurant', 'updated_at'))
        if cart_item:
            cart_item.quantity = new_quantity
            cart_item.save(update_fields=('quantity', 'updated_at'))
        else:
            CartItem.objects.create(cart=cart, menu_item=item, quantity=quantity)
    request.session.pop('checkout_token', None)
    messages.success(request, f'{item.name} was added to your cart.')
    return redirect('myapp:cart')


@customer_required
def cart(request):
    current_cart = _get_cart(request.user)
    return render(request, 'cart.html', _cart_context(current_cart))


def _cart_context(current_cart):
    rows, subtotal, delivery_fee, total_quantity, total, has_unavailable_items = _cart_rows(current_cart)
    return {
        'cart': current_cart, 'cart_items': rows, 'subtotal': subtotal, 'delivery_fee': delivery_fee,
        'total_quantity': total_quantity, 'total': total, 'has_unavailable_items': has_unavailable_items,
    }


@customer_required
@require_POST
def updatecart(request):
    current_cart = _get_cart(request.user)
    if current_cart is None:
        messages.info(request, 'Your cart is empty.')
        return redirect('myapp:cart')
    cart_items = list(current_cart.items.all())
    updates = []
    try:
        for cart_item in cart_items:
            raw_quantity = request.POST.get(f'quantity_{cart_item.menu_item_id}')
            if raw_quantity is None:
                continue
            quantity = int(raw_quantity)
            if quantity < 1 or quantity > 20:
                raise ValueError
            updates.append((cart_item, quantity))
    except (ValueError, TypeError):
        messages.error(request, 'Choose a quantity from 1 to 20 for every dish.')
        return redirect('myapp:cart')
    with transaction.atomic():
        for cart_item, quantity in updates:
            cart_item.quantity = quantity
            cart_item.save(update_fields=('quantity', 'updated_at'))
    request.session.pop('checkout_token', None)
    messages.success(request, 'Cart quantities updated.')
    return redirect('myapp:cart')


@customer_required
@require_POST
def deletecart(request):
    current_cart = _get_cart(request.user)
    item_id = request.POST.get('item_id', '')
    if current_cart and item_id.isdecimal():
        deleted, _ = current_cart.items.filter(menu_item_id=int(item_id)).delete()
        if deleted:
            if not current_cart.items.exists():
                current_cart.restaurant = None
                current_cart.save(update_fields=('restaurant', 'updated_at'))
            messages.success(request, 'Dish removed from your cart.')
        else:
            messages.info(request, 'That dish was not in your cart.')
    request.session.pop('checkout_token', None)
    return redirect('myapp:cart')


@customer_required
@require_POST
def clearcart(request):
    current_cart = _get_cart(request.user)
    if current_cart:
        current_cart.items.all().delete()
        current_cart.restaurant = None
        current_cart.save(update_fields=('restaurant', 'updated_at'))
    request.session.pop('checkout_token', None)
    messages.success(request, 'Your cart was cleared.')
    return redirect('myapp:cart')


@customer_required
def checkout(request):
    current_cart = _get_cart(request.user)
    rows, _, _, _, _, has_unavailable_items = _cart_rows(current_cart)
    if not rows:
        return redirect('myapp:cart')
    if has_unavailable_items:
        messages.error(request, 'Remove unavailable dishes from your cart before checkout.')
        return redirect('myapp:cart')
    profile, _ = CustomerProfile.objects.get_or_create(user=request.user)
    token = request.session.get('checkout_token')
    if not token:
        token = str(uuid4())
        request.session['checkout_token'] = token
    context = _checkout_context(request, current_cart, checkout_token=token)
    context['profile'] = profile
    return render(request, 'checkout.html', context)


@customer_required
@require_POST
def placeorder(request):
    raw_token = request.POST.get('checkout_token', '')
    try:
        checkout_token = UUID(raw_token)
    except (ValueError, TypeError, AttributeError):
        messages.error(request, 'Checkout expired. Please review your cart and try again.')
        return redirect('myapp:checkout')
    existing_order = Order.objects.filter(checkout_token=checkout_token).first()
    if existing_order:
        if existing_order.customer_id != request.user.pk:
            messages.error(request, 'That checkout token is invalid. Please review your cart and try again.')
            return redirect('myapp:checkout')
        messages.info(request, 'This checkout was already submitted.')
        return redirect('myapp:thankyou', order_id=existing_order.pk)

    current_cart = _get_cart(request.user)
    rows, subtotal, delivery_fee, total_quantity, total, has_unavailable_items = _cart_rows(current_cart)
    if not rows:
        messages.error(request, 'Your cart is empty. Add a dish before checkout.')
        return redirect('myapp:cart')
    addresses = Address.objects.filter(customer=request.user)
    try:
        address = addresses.get(pk=request.POST.get('address_id'))
    except (Address.DoesNotExist, ValueError, TypeError):
        context = _checkout_context(
            request, current_cart, error='Select one of your saved delivery addresses.',
            checkout_token=checkout_token,
        )
        context['profile'], _ = CustomerProfile.objects.get_or_create(user=request.user)
        return render(request, 'checkout.html', context, status=400)
    if request.POST.get('payment_method') != 'cash':
        context = _checkout_context(
            request, current_cart, error='Select Cash on Delivery to continue.', selected_address=address,
            checkout_token=checkout_token,
        )
        context['profile'], _ = CustomerProfile.objects.get_or_create(user=request.user)
        return render(request, 'checkout.html', context, status=400)
    try:
        with transaction.atomic():
            duplicate_order = Order.objects.filter(checkout_token=checkout_token).first()
            if duplicate_order:
                if duplicate_order.customer_id == request.user.pk:
                    return redirect('myapp:thankyou', order_id=duplicate_order.pk)
                raise ValueError('The checkout token is invalid.')
            locked_cart = _get_cart(request.user, lock=True)
            if locked_cart is None:
                raise ValueError('The cart is empty.')
            fresh_cart_items = list(
                locked_cart.items.select_for_update().select_related('menu_item', 'menu_item__restaurant',
                                                                       'menu_item__category').order_by('pk')
            )
            if not fresh_cart_items:
                raise ValueError('The cart is empty.')
            fresh_rows = []
            for cart_item in fresh_cart_items:
                item = MenuItem.objects.get(
                    pk=cart_item.menu_item_id, is_available=True, restaurant__is_active=True,
                    restaurant__is_available=True,
                )
                if item.category_id and not item.category.is_active:
                    raise ValueError('A dish category is unavailable.')
                quantity = cart_item.quantity
                if quantity < 1 or quantity > 20:
                    raise ValueError('A dish quantity is invalid.')
                fresh_rows.append((cart_item, item, quantity))
            restaurant_id = fresh_rows[0][1].restaurant_id
            if locked_cart.restaurant_id != restaurant_id or any(row[1].restaurant_id != restaurant_id for row in fresh_rows):
                raise ValueError('Your cart contains dishes from more than one restaurant.')
            subtotal = sum((item.price * quantity for _, item, quantity in fresh_rows), Decimal('0.00'))
            delivery_fee = settings.DINEQUICK_DELIVERY_FEE
            total = subtotal + delivery_fee
            order = Order.objects.create(
                customer=request.user, restaurant_id=restaurant_id, subtotal=subtotal,
                delivery_fee=delivery_fee, total_amount=total,
                payment_method=Order.PaymentMethod.CASH_ON_DELIVERY,
                delivery_name=address.recipient_name, phone=address.phone,
                address=address.address_line, city=address.city, state=address.state, pincode=address.pincode,
                checkout_token=checkout_token,
            )
            OrderStatusHistory.objects.create(
                order=order, previous_status='', status=order.status, changed_by=request.user,
            )
            for _, item, quantity in fresh_rows:
                OrderItem.objects.create(
                    order=order, menu_item=item, item_name=item.name, quantity=quantity, price=item.price,
                )
            notify_manager_of_new_order(order)
            locked_cart.items.all().delete()
            locked_cart.restaurant = None
            locked_cart.save(update_fields=('restaurant', 'updated_at'))
    except IntegrityError:
        existing_order = Order.objects.filter(checkout_token=checkout_token).first()
        if existing_order and existing_order.customer_id == request.user.pk:
            return redirect('myapp:thankyou', order_id=existing_order.pk)
        if existing_order:
            messages.error(request, 'That checkout token is invalid. Please review your cart and try again.')
            return redirect('myapp:checkout')
        raise
    except (MenuItem.DoesNotExist, ValueError):
        messages.error(request, 'A dish is no longer available or your cart changed. Review it before trying again.')
        return redirect('myapp:cart')

    request.session.pop('checkout_token', None)
    messages.success(request, f'Order {order.order_number} was placed successfully.')
    try:
        send_mail('FreshBite order confirmation', f'Your order #{order.pk} has been received. Total: ₹{order.total_amount}.',
                  settings.DEFAULT_FROM_EMAIL, [request.user.email], fail_silently=False)
    except Exception:
        pass
    log_file = Path(settings.BASE_DIR) / 'orders_log.txt'
    log_handle = None
    try:
        log_handle = log_file.open('a', encoding='utf-8')
        log_handle.write(f'Order #{order.pk} | {request.user.username} | {order.total_amount}\n')
    except Exception:
        pass
    finally:
        if log_handle:
            log_handle.close()
    return redirect('myapp:thankyou', order_id=order.pk)


@customer_required
def thankyou(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related('restaurant').prefetch_related('items', 'status_history__changed_by'),
        pk=order_id, customer=request.user,
    )
    return _render_order_tracking(request, order)


@customer_required
def myorders(request):
    orders = Order.objects.filter(customer=request.user).select_related('restaurant').prefetch_related(
        'items', 'status_history',
    )
    return render(request, 'order_history.html', {'orders': orders})


@customer_required
def orderdetail(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related('restaurant').prefetch_related('items', 'status_history__changed_by'),
        pk=order_id, customer=request.user,
    )
    return _render_order_tracking(request, order)


def _render_order_tracking(request, order):
    steps = [
        Order.Status.PENDING,
        Order.Status.CONFIRMED,
        Order.Status.PREPARING,
        Order.Status.READY_FOR_PICKUP,
        Order.Status.OUT_FOR_DELIVERY,
        Order.Status.DELIVERED,
    ]
    current_index = steps.index(order.status) if order.status in steps else -1
    tracking_steps = [
        {
            'label': 'Ready' if status == Order.Status.READY_FOR_PICKUP else status,
            'is_complete': current_index >= index and current_index >= 0,
            'is_current': current_index == index,
        }
        for index, status in enumerate(steps)
    ]
    return render(request, 'order_confirmation.html', {
        'order': order,
        'tracking_steps': tracking_steps,
        'is_terminal_status': order.status in {Order.Status.CANCELLED, Order.Status.REJECTED},
        'can_cancel': order.status in {Order.Status.PENDING, Order.Status.CONFIRMED},
    })


@customer_required
@require_POST
def customer_cancel_order(request, order_id):
    order = get_object_or_404(Order, pk=order_id, customer=request.user)
    try:
        transition_order(
            order_id=order.pk, actor=request.user, new_status=Order.Status.CANCELLED,
            reason=request.POST.get('reason', ''),
        )
    except InvalidOrderTransition as error:
        messages.error(request, str(error))
    else:
        messages.success(request, 'Your order was cancelled.')
    return redirect('myapp:orderdetail', order_id=order.pk)


def _role_landing(user):
    role = user_role(user)
    if role == 'platform_admin':
        return redirect('myapp:platform_dashboard')
    if role == 'restaurant_manager':
        return redirect('myapp:manager_dashboard')
    return redirect('myapp:home')


def _save_customer_profile(request, profile, form):
    if not form.is_valid():
        return False
    with transaction.atomic():
        request.user.first_name = form.cleaned_data['first_name'].strip()
        request.user.last_name = form.cleaned_data['last_name'].strip()
        request.user.email = form.cleaned_data['email']
        request.user.save(update_fields=('first_name', 'last_name', 'email'))
        updated_profile = form.save(commit=False)
        updated_profile.user = request.user
        updated_profile.save()
    messages.success(request, 'Your profile has been updated.')
    return True


@customer_required
def uprofile(request):
    customer, _ = CustomerProfile.objects.get_or_create(user=request.user)
    if request.method == 'POST':
        # Keep the existing account endpoint compatible with earlier profile forms.
        form = CustomerProfileForm(request.POST, request.FILES, instance=customer, user=request.user)
        if _save_customer_profile(request, customer, form):
            return redirect('myapp:profile')
    else:
        form = None
    return render(request, 'account.html', {
        'customer': customer,
        'addresses': Address.objects.filter(customer=request.user),
        'orders': Order.objects.filter(customer=request.user).select_related('restaurant').order_by('-created_at')[:5],
        'form': form,
    })


@customer_required
def profile_edit(request):
    customer, _ = CustomerProfile.objects.get_or_create(user=request.user)
    form = CustomerProfileForm(
        request.POST if request.method == 'POST' else None,
        request.FILES if request.method == 'POST' else None,
        instance=customer,
        user=request.user,
    )
    if request.method == 'POST' and _save_customer_profile(request, customer, form):
        return redirect('myapp:profile')
    return render(request, 'profile_edit.html', {'customer': customer, 'form': form})


@customer_required
def address_list(request):
    return render(request, 'address_list.html', {'addresses': Address.objects.filter(customer=request.user)})


def _save_address(request, address=None):
    form = AddressForm(request.POST if request.method == 'POST' else None, instance=address)
    if request.method != 'POST' or not form.is_valid():
        return form, False

    with transaction.atomic():
        existing = Address.objects.filter(customer=request.user, is_default=True)
        if address is not None:
            existing = existing.exclude(pk=address.pk)
        has_other_default = existing.exists()
        make_default = form.cleaned_data['is_default'] or not has_other_default
        if make_default:
            Address.objects.filter(customer=request.user).update(is_default=False)
        saved = form.save(commit=False)
        saved.customer = request.user
        saved.is_default = make_default
        saved.save()
    messages.success(request, 'Delivery address saved.')
    return form, True


@customer_required
def address_add(request):
    form, saved = _save_address(request)
    next_url = request.POST.get('next') or request.GET.get('next', '')
    if saved:
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
        ):
            return redirect(next_url)
        return redirect('myapp:address_list')
    return render(request, 'address_form.html', {
        'form': form, 'heading': 'Add delivery address', 'next_url': next_url,
    })


@customer_required
def address_edit(request, address_id):
    address = get_object_or_404(Address, pk=address_id, customer=request.user)
    form, saved = _save_address(request, address)
    if saved:
        return redirect('myapp:address_list')
    return render(request, 'address_form.html', {'form': form, 'heading': 'Edit delivery address'})


@customer_required
@require_POST
def address_delete(request, address_id):
    address = get_object_or_404(Address, pk=address_id, customer=request.user)
    was_default = address.is_default
    with transaction.atomic():
        address.delete()
        if was_default:
            replacement = Address.objects.filter(customer=request.user).order_by('-created_at').first()
            if replacement:
                replacement.is_default = True
                replacement.save(update_fields=('is_default', 'updated_at'))
    messages.success(request, 'Delivery address deleted.')
    return redirect('myapp:address_list')


@customer_required
@require_POST
def address_set_default(request, address_id):
    address = get_object_or_404(Address, pk=address_id, customer=request.user)
    with transaction.atomic():
        Address.objects.filter(customer=request.user, is_default=True).update(is_default=False)
        address.is_default = True
        address.save(update_fields=('is_default', 'updated_at'))
    messages.success(request, 'Default delivery address updated.')
    return redirect('myapp:address_list')


def register(request):
    if request.user.is_authenticated:
        return _role_landing(request.user)
    form = CustomerRegistrationForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                user = form.save(commit=False)
                user.save()
                CustomerProfile.objects.create(user=user, phone=form.cleaned_data['phone'].strip())
        except IntegrityError:
            form.add_error(None, 'That username or email is already registered. Please choose another.')
        else:
            auth_login(request, user)
            messages.success(request, 'Your customer account has been created.')
            return _role_landing(user)
    return render(request, 'register.html', {'form': form})


def user_login(request):
    if request.user.is_authenticated:
        return _role_landing(request.user)
    form = LoginForm(request.POST if request.method == 'POST' else None)
    next_url = request.POST.get('next') or request.GET.get('next', '')
    if request.method == 'GET' and (next_url.startswith('/cart/add/') or next_url.startswith('/food/')):
        messages.info(request, 'Please login first to add items to your cart.')
    if request.method == 'POST' and form.is_valid():
        identity = form.cleaned_data['username'].strip()
        password = form.cleaned_data['password']
        user = authenticate(request, username=identity, password=password)
        if user is None:
            email_matches = list(User.objects.filter(email__iexact=identity)[:2])
            if len(email_matches) == 1:
                user = authenticate(request, username=email_matches[0].get_username(), password=password)
        if user is None:
            form.add_error(None, 'Username/email or password is incorrect.')
        else:
            auth_login(request, user)
            messages.success(request, 'You are now logged in.')
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return _role_landing(user)
    return render(request, 'login.html', {'form': form, 'next': next_url})


@require_POST
def user_logout(request):
    auth_logout(request)
    messages.success(request, 'You have been logged out.')
    return redirect('myapp:home')


@manager_required
def manager_dashboard(request):
    manager = RestaurantManagerProfile.objects.select_related('restaurant').get(user=request.user, is_active=True)
    restaurant = manager.restaurant
    orders = Order.objects.filter(restaurant=restaurant).order_by('-created_at', '-pk')
    order_totals = orders.aggregate(
        total=Count('pk'),
        pending=Count('pk', filter=Q(status=Order.Status.PENDING)),
        delivered=Count('pk', filter=Q(status=Order.Status.DELIVERED)),
    )
    menu_items = restaurant.menu_items.all()
    available_item_count = menu_items.filter(
        is_available=True, restaurant__is_active=True, restaurant__is_available=True,
    ).filter(Q(category__is_active=True) | Q(category__isnull=True)).count()
    menu_item_count = menu_items.count()
    status_counts = {
        row['status']: row['total']
        for row in Order.objects.filter(restaurant=restaurant).order_by().values('status').annotate(total=Count('pk'))
    }
    sales = orders.filter(status=Order.Status.DELIVERED).aggregate(total=Sum('total_amount'))['total'] or Decimal('0.00')
    stats = {
        'total_orders': order_totals['total'],
        'pending_orders': order_totals['pending'],
        'completed_orders': order_totals['delivered'],
        'total_sales': sales,
        'menu_item_count': menu_item_count,
        'category_count': restaurant.categories.count(),
        'available_item_count': available_item_count,
        'unavailable_item_count': menu_item_count - available_item_count,
        'review_count': restaurant.reviews.count(),
        'average_rating': restaurant.reviews.aggregate(value=Avg('rating'))['value'],
    }
    return render(request, 'manager_dashboard.html', {
        'restaurant': restaurant,
        'stats': stats,
        'order_status_counts': [
            (status, status_counts.get(status, 0)) for status in Order.Status.values
        ],
        'recent_orders': orders.only('id', 'order_number', 'status', 'created_at', 'total_amount')[:8],
        'recent_menu_updates': restaurant.menu_items.select_related('category').order_by('-updated_at')[:6],
    })


@manager_required
def manager_reviews(request):
    restaurant = _manager_restaurant(request)
    reviews = restaurant.reviews.select_related('customer', 'order').order_by('-created_at', '-pk')
    paginator = Paginator(reviews, 15)
    page_obj = paginator.get_page(request.GET.get('page'))
    return render(request, 'manager_reviews.html', {
        'restaurant': restaurant, 'reviews': page_obj.object_list, 'page_obj': page_obj,
        'average_rating': restaurant.reviews.aggregate(value=Avg('rating'))['value'],
        'review_count': paginator.count,
    })


@manager_required
def manager_orders(request):
    manager = RestaurantManagerProfile.objects.select_related('restaurant').get(user=request.user, is_active=True)
    orders = Order.objects.filter(restaurant_id=manager.restaurant_id).select_related(
        'customer', 'restaurant',
    ).prefetch_related('items').order_by('-created_at', '-pk')
    selected_status = request.GET.get('status', '').strip()
    if selected_status in Order.Status.values:
        orders = orders.filter(status=selected_status)
    else:
        selected_status = ''
    order_number = request.GET.get('order_number', '').strip()
    if order_number:
        orders = orders.filter(order_number__icontains=order_number)
    raw_date = request.GET.get('date', '').strip()
    order_date = parse_date(raw_date) if raw_date else None
    if order_date:
        orders = orders.filter(created_at__date=order_date)
    elif raw_date:
        orders = orders.none()
    paginator = Paginator(orders, 15)
    page_obj = paginator.get_page(request.GET.get('page'))
    preserved = request.GET.copy()
    preserved.pop('page', None)
    return render(request, 'manager_orders.html', {
        'restaurant': manager.restaurant,
        'orders': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'querystring': preserved.urlencode(),
        'statuses': Order.Status.choices,
        'selected_status': selected_status,
        'order_number': order_number,
        'order_date': raw_date,
    })


@manager_required
def manager_order_detail(request, order_id):
    manager = RestaurantManagerProfile.objects.select_related('restaurant').get(user=request.user, is_active=True)
    order = get_object_or_404(
        Order.objects.select_related('customer', 'restaurant').prefetch_related('items', 'status_history__changed_by'),
        pk=order_id, restaurant_id=manager.restaurant_id,
    )
    transitions = STATUS_TRANSITIONS.get(order.status, set()) - {Order.Status.CANCELLED}
    return render(request, 'manager_order_detail.html', {
        'restaurant': manager.restaurant,
        'order': order,
        'available_transitions': [status for status in Order.Status.values if status in transitions],
    })


@manager_required
@require_POST
def manager_update_order_status(request, order_id):
    manager = RestaurantManagerProfile.objects.select_related('restaurant').get(user=request.user, is_active=True)
    order = get_object_or_404(Order, pk=order_id, restaurant_id=manager.restaurant_id)
    try:
        transition_order(
            order_id=order.pk,
            actor=request.user,
            new_status=request.POST.get('status', ''),
            reason=request.POST.get('reason', ''),
        )
    except InvalidOrderTransition as error:
        messages.error(request, str(error))
    else:
        status_label = dict(Order.Status.choices).get(request.POST.get('status'), request.POST.get('status'))
        messages.success(request, f'Order status updated to {status_label}.')
    return redirect('myapp:manager_order_detail', order_id=order.pk)


@manager_required
def manager_restaurant(request, restaurant_id):
    restaurant = assigned_restaurant_or_404(request.user, restaurant_id)
    form = RestaurantManagementForm(request.POST or None, request.FILES or None, instance=restaurant)
    if request.method == 'POST' and form.is_valid():
        # Ownership and platform approval are intentionally not form fields.
        form.save()
        messages.success(request, 'Restaurant information updated.')
        return redirect('myapp:manager_restaurant', restaurant_id=restaurant.pk)
    return render(request, 'manager_restaurant.html', {'restaurant': restaurant, 'form': form})


def _manager_restaurant(request):
    return RestaurantManagerProfile.objects.select_related('restaurant').get(
        user=request.user, is_active=True,
    ).restaurant


@manager_required
def manager_categories(request):
    restaurant = _manager_restaurant(request)
    return render(request, 'manager_categories.html', {
        'restaurant': restaurant, 'categories': restaurant.categories.all(),
    })


@manager_required
def manager_category_add(request):
    restaurant = _manager_restaurant(request)
    form = MenuCategoryForm(request.POST or None, restaurant=restaurant)
    if request.method == 'POST' and form.is_valid():
        category = form.save(commit=False)
        category.restaurant = restaurant
        category.save()
        messages.success(request, 'Menu category created.')
        return redirect('myapp:manager_categories')
    return render(request, 'manager_category_form.html', {'restaurant': restaurant, 'form': form, 'heading': 'Add category'})


@manager_required
def manager_category_edit(request, category_id):
    restaurant = _manager_restaurant(request)
    category = get_object_or_404(MenuCategory, pk=category_id, restaurant=restaurant)
    form = MenuCategoryForm(request.POST or None, instance=category, restaurant=restaurant)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Menu category updated.')
        return redirect('myapp:manager_categories')
    return render(request, 'manager_category_form.html', {'restaurant': restaurant, 'form': form, 'heading': 'Edit category'})


@manager_required
@require_POST
def manager_category_delete(request, category_id):
    restaurant = _manager_restaurant(request)
    category = get_object_or_404(MenuCategory, pk=category_id, restaurant=restaurant)
    if category.menu_items.exists():
        messages.error(request, 'This category still has menu items. Move or remove those items before deleting it.')
    else:
        category.delete()
        messages.success(request, 'Menu category deleted.')
    return redirect('myapp:manager_categories')


@manager_required
def manager_menu_items(request):
    restaurant = _manager_restaurant(request)
    items = restaurant.menu_items.select_related('category').all()
    query = request.GET.get('q', '').strip()
    category_id = request.GET.get('category', '').strip()
    availability = request.GET.get('availability', '').strip()
    if query:
        items = items.filter(name__icontains=query) | items.filter(description__icontains=query)
    if category_id:
        items = items.filter(category_id=category_id) if category_id.isdecimal() else items.none()
    if availability in ('available', 'unavailable'):
        items = items.filter(is_available=(availability == 'available'))
    return render(request, 'manager_menu_items.html', {
        'restaurant': restaurant, 'items': items, 'categories': restaurant.categories.all(),
        'search': query, 'selected_category': category_id, 'availability': availability,
    })


@manager_required
def manager_menu_item_add(request):
    restaurant = _manager_restaurant(request)
    form = MenuItemManagementForm(request.POST or None, request.FILES or None, restaurant=restaurant)
    if request.method == 'POST' and form.is_valid():
        item = form.save(commit=False)
        item.restaurant = restaurant
        item.save()
        messages.success(request, 'Menu item created.')
        return redirect('myapp:manager_menu_items')
    return render(request, 'manager_menu_item_form.html', {'restaurant': restaurant, 'form': form, 'heading': 'Add menu item'})


@manager_required
def manager_menu_item_edit(request, item_id):
    restaurant = _manager_restaurant(request)
    item = get_object_or_404(MenuItem, pk=item_id, restaurant=restaurant)
    form = MenuItemManagementForm(request.POST or None, request.FILES or None, instance=item, restaurant=restaurant)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Menu item updated.')
        return redirect('myapp:manager_menu_items')
    return render(request, 'manager_menu_item_form.html', {'restaurant': restaurant, 'form': form, 'heading': 'Edit menu item'})


@manager_required
@require_POST
def manager_menu_item_delete(request, item_id):
    restaurant = _manager_restaurant(request)
    item = get_object_or_404(MenuItem, pk=item_id, restaurant=restaurant)
    try:
        item.delete()
    except ProtectedError:
        item.is_available = False
        item.save(update_fields=('is_available', 'updated_at'))
        messages.info(request, 'This item has order or cart history, so it was made unavailable instead of deleted.')
    else:
        messages.success(request, 'Menu item deleted.')
    return redirect('myapp:manager_menu_items')


@platform_admin_required
def platform_dashboard(request):
    return render(request, 'platform_dashboard.html', {
        'users': User.objects.filter(is_superuser=False).order_by('username'),
        'restaurants': Restaurant.objects.order_by('name'),
        'manager_form': ManagerAssignmentForm(),
        'customer_count': User.objects.filter(is_superuser=False).count(),
        'manager_count': RestaurantManagerProfile.objects.filter(is_active=True).count(),
        'restaurant_count': Restaurant.objects.count(),
        'order_count': Order.objects.count(),
        'total_sales': Order.objects.filter(status=Order.Status.DELIVERED)
        .aggregate(total=Sum('total_amount'))['total'] or Decimal('0.00'),
    })


@platform_admin_required
@require_POST
def platform_assign_manager(request):
    form = ManagerAssignmentForm(request.POST)
    if form.is_valid():
        RestaurantManagerProfile.objects.update_or_create(
            user=form.cleaned_data['user'],
            defaults={'restaurant': form.cleaned_data['restaurant'], 'is_active': True},
        )
        messages.success(request, 'Restaurant manager assignment saved.')
    else:
        messages.error(request, ' '.join(form.errors.get('user', []) + form.errors.get('restaurant', []))
                       or 'Select an available user and restaurant.')
    return redirect('myapp:platform_dashboard')


@platform_admin_required
@require_POST
def platform_user_status(request, user_id):
    target = get_object_or_404(User, pk=user_id, is_superuser=False)
    action = request.POST.get('action')
    if action not in {'activate', 'deactivate'}:
        messages.error(request, 'Choose a valid account action.')
    else:
        target.is_active = action == 'activate'
        target.save(update_fields=('is_active',))
        messages.success(request, f'Account {action}d.')
    return redirect('myapp:platform_dashboard')


@platform_admin_required
@require_POST
def platform_restaurant_status(request, restaurant_id):
    restaurant = get_object_or_404(Restaurant, pk=restaurant_id)
    action = request.POST.get('action')
    if action not in {'approve', 'deactivate'}:
        messages.error(request, 'Choose a valid restaurant action.')
    else:
        restaurant.is_active = action == 'approve'
        restaurant.save(update_fields=('is_active', 'updated_at'))
        messages.success(request, f'Restaurant {action}d.')
    return redirect('myapp:platform_dashboard')


def contact(request):
    return render(request, 'contact.html')

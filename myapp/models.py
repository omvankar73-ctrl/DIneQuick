from decimal import Decimal
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Restaurant(TimestampedModel):
    name = models.CharField(max_length=150)
    cuisine = models.CharField(max_length=80, default='Other')
    description = models.TextField()
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=20)
    image = models.ImageField(upload_to='restaurants/', blank=True)
    opening_time = models.TimeField(null=True, blank=True)
    closing_time = models.TimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    is_available = models.BooleanField(default=True)

    class Meta:
        ordering = ('name',)
        indexes = [models.Index(fields=('is_active', 'is_available', 'city'))]

    def __str__(self):
        return self.name


class RestaurantManagerProfile(TimestampedModel):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='restaurant_manager_profile',
    )
    restaurant = models.OneToOneField(
        Restaurant,
        on_delete=models.PROTECT,
        related_name='manager_profile',
    )
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f'{self.user} — {self.restaurant.name}'


class CustomerProfile(TimestampedModel):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='customer_profile',
    )
    phone = models.CharField(max_length=20, blank=True)
    photo = models.ImageField(upload_to='profiles/', blank=True)

    def __str__(self):
        return self.user.get_username()


class Address(TimestampedModel):
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='delivery_addresses',
    )
    label = models.CharField(max_length=50, blank=True)
    recipient_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=20)
    address_line = models.TextField()
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    pincode = models.CharField(max_length=20)
    is_default = models.BooleanField(default=False)

    class Meta:
        ordering = ('-is_default', '-created_at')
        indexes = [models.Index(fields=('customer', 'is_default'))]
        constraints = [
            models.UniqueConstraint(
                fields=('customer',),
                condition=Q(is_default=True),
                name='uniq_default_address_per_customer',
            ),
        ]

    def __str__(self):
        return f'{self.label or self.city} — {self.customer}'


class MenuCategory(TimestampedModel):
    restaurant = models.ForeignKey(
        Restaurant,
        on_delete=models.PROTECT,
        related_name='categories',
    )
    name = models.CharField(max_length=80)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ('sort_order', 'name')
        constraints = [
            models.UniqueConstraint(fields=('restaurant', 'name'), name='uniq_category_name_per_restaurant'),
        ]

    def __str__(self):
        return self.name


class MenuItem(TimestampedModel):
    class DietaryType(models.TextChoices):
        VEGETARIAN = 'veg', 'Vegetarian'
        NON_VEGETARIAN = 'non_veg', 'Non-vegetarian'

    restaurant = models.ForeignKey(
        Restaurant,
        on_delete=models.PROTECT,
        related_name='menu_items',
    )
    category = models.ForeignKey(
        MenuCategory,
        on_delete=models.PROTECT,
        related_name='menu_items',
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=150)
    description = models.TextField()
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=(MinValueValidator(Decimal('0.01')),),
    )
    image = models.ImageField(upload_to='menu_items/', blank=True)
    dietary_type = models.CharField(max_length=10, choices=DietaryType.choices, default=DietaryType.VEGETARIAN)
    is_available = models.BooleanField(default=True)

    class Meta:
        ordering = ('name',)
        indexes = [
            models.Index(fields=('restaurant', 'is_available')),
            models.Index(fields=('category', 'dietary_type')),
        ]
        constraints = [models.CheckConstraint(condition=Q(price__gt=0), name='menuitem_price_gt_zero')]

    def __str__(self):
        return f'{self.name} ({self.restaurant.name})'


class Cart(TimestampedModel):
    customer = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='shopping_cart',
    )
    restaurant = models.ForeignKey(
        Restaurant,
        on_delete=models.PROTECT,
        related_name='carts',
        null=True,
        blank=True,
    )

    def __str__(self):
        return f'Cart for {self.customer}'


class CartItem(TimestampedModel):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name='items')
    menu_item = models.ForeignKey(MenuItem, on_delete=models.PROTECT, related_name='cart_items')
    quantity = models.PositiveSmallIntegerField(validators=(MinValueValidator(1), MaxValueValidator(99)))

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('cart', 'menu_item'), name='uniq_menu_item_per_cart'),
            models.CheckConstraint(condition=Q(quantity__gte=1), name='cartitem_quantity_gte_one'),
        ]

    def clean(self):
        super().clean()
        if self.cart_id and self.menu_item_id:
            if self.cart.restaurant_id and self.cart.restaurant_id != self.menu_item.restaurant_id:
                raise ValidationError({'menu_item': 'Cart items must belong to the cart restaurant.'})
            if (not self.menu_item.is_available or not self.menu_item.restaurant.is_active
                    or not self.menu_item.restaurant.is_available):
                raise ValidationError({'menu_item': 'Unavailable menu items cannot be added to a cart.'})

    def __str__(self):
        return f'{self.quantity} x {self.menu_item.name}'


class Order(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = 'Pending', 'Pending'
        CONFIRMED = 'Confirmed', 'Confirmed'
        PREPARING = 'Preparing', 'Preparing'
        READY_FOR_PICKUP = 'Ready for Pickup', 'Ready for Pickup'
        OUT_FOR_DELIVERY = 'Out for Delivery', 'Out for Delivery'
        DELIVERED = 'Delivered', 'Delivered'
        CANCELLED = 'Cancelled', 'Cancelled'
        REJECTED = 'Rejected', 'Rejected'

    class PaymentMethod(models.TextChoices):
        CASH_ON_DELIVERY = 'cash', 'Cash on Delivery'

    class PaymentStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        PAID = 'paid', 'Paid'
        FAILED = 'failed', 'Failed'
        REFUNDED = 'refunded', 'Refunded'

    order_number = models.UUIDField(default=uuid4, unique=True, editable=False)
    checkout_token = models.UUIDField(null=True, blank=True, unique=True, editable=False)
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='orders',
    )
    restaurant = models.ForeignKey(Restaurant, on_delete=models.PROTECT, related_name='orders')
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.CASH_ON_DELIVERY,
    )
    payment_status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING,
    )
    delivery_name = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=100, blank=True)
    pincode = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)

    class Meta:
        ordering = ('-created_at',)
        indexes = [models.Index(fields=('restaurant', 'status', '-created_at'))]
        constraints = [
            models.CheckConstraint(condition=Q(subtotal__gte=0), name='order_subtotal_nonnegative'),
            models.CheckConstraint(condition=Q(delivery_fee__gte=0), name='order_delivery_fee_nonnegative'),
            models.CheckConstraint(condition=Q(total_amount__gte=0), name='order_total_nonnegative'),
        ]

    def __str__(self):
        return f'Order {self.order_number} — {self.customer}'

    @property
    def customer_name(self):
        return self.delivery_name or self.customer.get_full_name() or self.customer.get_username()


class OrderItem(TimestampedModel):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    menu_item = models.ForeignKey(
        MenuItem,
        on_delete=models.SET_NULL,
        related_name='order_items',
        null=True,
        blank=True,
    )
    item_name = models.CharField(max_length=150)
    quantity = models.PositiveSmallIntegerField(validators=(MinValueValidator(1), MaxValueValidator(99)))
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=(MinValueValidator(Decimal('0.01')),),
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gte=1), name='orderitem_quantity_gte_one'),
            models.CheckConstraint(condition=Q(price__gt=0), name='orderitem_price_gt_zero'),
        ]

    def clean(self):
        super().clean()
        if self.order_id and self.menu_item_id and self.order.restaurant_id != self.menu_item.restaurant_id:
            raise ValidationError({'menu_item': 'Order items must belong to the order restaurant.'})

    def save(self, *args, **kwargs):
        if not self.item_name and self.menu_item_id:
            self.item_name = self.menu_item.name
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.quantity} x {self.item_name}'

    @property
    def line_total(self):
        return self.price * self.quantity


class OrderStatusHistory(TimestampedModel):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='status_history')
    previous_status = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=20, choices=Order.Status.choices)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='order_status_changes',
        null=True,
        blank=True,
    )
    reason = models.TextField(blank=True)

    class Meta:
        ordering = ('created_at', 'pk')
        indexes = [models.Index(fields=('order', 'created_at'))]

    def __str__(self):
        return f'{self.order.order_number}: {self.previous_status or "New"} → {self.status}'


class Review(TimestampedModel):
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='reviews')
    restaurant = models.ForeignKey(Restaurant, on_delete=models.PROTECT, related_name='reviews')
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name='review')
    rating = models.PositiveSmallIntegerField(validators=(MinValueValidator(1), MaxValueValidator(5)))
    comment = models.TextField(blank=True)

    class Meta:
        ordering = ('-created_at',)
        indexes = [models.Index(fields=('restaurant', '-created_at'))]
        constraints = [
            models.CheckConstraint(condition=Q(rating__gte=1, rating__lte=5), name='review_rating_1_to_5'),
            models.UniqueConstraint(fields=('customer', 'restaurant'), name='uniq_review_customer_restaurant'),
        ]

    def clean(self):
        super().clean()
        if not self.order_id:
            return
        if self.customer_id and self.order.customer_id != self.customer_id:
            raise ValidationError({'order': 'A review must reference your own order.'})
        if self.restaurant_id and self.order.restaurant_id != self.restaurant_id:
            raise ValidationError({'restaurant': 'The reviewed restaurant must match the order restaurant.'})
        if self.order.status != Order.Status.DELIVERED:
            raise ValidationError({'order': 'Only delivered orders can be reviewed.'})
        duplicate = Review.objects.filter(customer_id=self.customer_id, restaurant_id=self.restaurant_id)
        if self.pk:
            duplicate = duplicate.exclude(pk=self.pk)
        if duplicate.exists():
            raise ValidationError('You can leave one review per restaurant. Edit your existing review instead.')

    def __str__(self):
        return f'{self.rating}/5 review for {self.restaurant.name}'


class Notification(TimestampedModel):
    class Kind(models.TextChoices):
        ORDER_PLACED = 'order_placed', 'Order placed'
        ORDER_CONFIRMED = 'order_confirmed', 'Order confirmed'
        ORDER_REJECTED = 'order_rejected', 'Order rejected'
        ORDER_PREPARING = 'order_preparing', 'Order preparing'
        ORDER_READY = 'order_ready', 'Order ready'
        ORDER_OUT_FOR_DELIVERY = 'order_out_for_delivery', 'Order out for delivery'
        ORDER_DELIVERED = 'order_delivered', 'Order delivered'
        ORDER_CANCELLED = 'order_cancelled', 'Order cancelled'
        REVIEW_RECEIVED = 'review_received', 'Review received'

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    order = models.ForeignKey(Order, on_delete=models.SET_NULL, related_name='notifications', null=True, blank=True)
    kind = models.CharField(max_length=32, choices=Kind.choices)
    title = models.CharField(max_length=150)
    message = models.TextField()
    is_read = models.BooleanField(default=False)

    class Meta:
        ordering = ('-created_at',)
        indexes = [models.Index(fields=('recipient', 'is_read', '-created_at'))]

    def __str__(self):
        return f'{self.title} — {self.recipient}'

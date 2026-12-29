from decimal import Decimal
from datetime import datetime, timezone
from unittest.mock import mock_open, patch

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ValidationError
from django.urls import reverse

from .models import (
    Address,
    Cart,
    CartItem,
    CustomerProfile,
    MenuCategory,
    MenuItem,
    Notification,
    Order,
    OrderItem,
    OrderStatusHistory,
    Restaurant,
    RestaurantManagerProfile,
    Review,
)
from .order_workflow import transition_order


class FreshBiteFlowTests(TestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(
            name='Test Kitchen', cuisine='Indian', description='Fresh food', address='Main Street', phone='1234567890'
        )
        self.other_restaurant = Restaurant.objects.create(
            name='Other Kitchen', cuisine='Italian', description='More food', address='High Street', phone='1234567890'
        )
        self.item = MenuItem.objects.create(
            restaurant=self.restaurant, name='Soup', description='Hot soup', price=Decimal('100.00')
        )
        self.other_item = MenuItem.objects.create(
            restaurant=self.other_restaurant, name='Pasta', description='Pasta', price=Decimal('150.00')
        )
        self.user = User.objects.create_user('fresh@example.com', 'fresh@example.com', 'FreshBitePass123!')
        CustomerProfile.objects.create(user=self.user, phone='9876543210')

    def test_public_browsing_and_authentication(self):
        response = self.client.get(reverse('myapp:home'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'navbar__cart')
        self.assertEqual(self.client.get(reverse('myapp:restaurants')).status_code, 200)
        self.assertEqual(self.client.get(reverse('myapp:menu'), {'restaurant': self.restaurant.pk}).status_code, 200)
        product_url = reverse('myapp:food_detail') + f'?food={self.item.pk}'
        response = self.client.get(product_url)
        self.assertContains(response, 'Login to Order')
        self.assertNotContains(response, 'Add to Cart')
        response = self.client.get(reverse('myapp:login'), {'next': product_url})
        self.assertContains(response, 'Please login first to add items to your cart.')
        response = self.client.post(reverse('myapp:register'), {
            'username': 'new-customer', 'full_name': 'New Customer', 'email': 'new@example.com',
            'phone': '1234567890', 'password1': 'FreshBitePass123!', 'password2': 'FreshBitePass123!',
        })
        self.assertRedirects(response, reverse('myapp:home'))
        self.assertTrue(User.objects.get(email='new@example.com').check_password('FreshBitePass123!'))
        self.client.post(reverse('myapp:logout'))
        response = self.client.post(reverse('myapp:login'), {
            'username': 'fresh@example.com', 'password': 'FreshBitePass123!', 'next': product_url,
        })
        self.assertRedirects(response, product_url)
        self.assertContains(self.client.get(reverse('myapp:home')), 'navbar__cart')
        self.assertEqual(self.client.post(reverse('myapp:logout')).status_code, 302)


    def test_anonymous_cart_actions_redirect_and_do_not_save_session_items(self):
        response = self.client.post(reverse('myapp:addcart'), {'item_id': self.item.pk, 'quantity': '1'})
        self.assertEqual(response.status_code, 302)
        response = self.client.get(response.url)
        self.assertContains(response, 'Please login first to add items to your cart.')
        protected_urls = [
            reverse('myapp:cart'), reverse('myapp:updatecart'), reverse('myapp:deletecart'),
            reverse('myapp:clearcart'), reverse('myapp:checkout'), reverse('myapp:placeorder'),
        ]
        for url in protected_urls:
            response = self.client.post(url, {'item_id': self.item.pk, 'quantity': '1'})
            self.assertEqual(response.status_code, 302, url)
            self.assertTrue(response.url.startswith(reverse('myapp:login')), response.url)
        self.assertNotIn('cart', self.client.session)

    def test_cart_single_restaurant_update_delete_and_checkout_order(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse('myapp:addcart'), {'item_id': self.item.pk, 'quantity': '2'})
        self.assertRedirects(response, reverse('myapp:cart'))
        response = self.client.post(reverse('myapp:addcart'), {'item_id': self.other_item.pk, 'quantity': '1'}, follow=True)
        self.assertContains(response, 'another restaurant')
        response = self.client.post(reverse('myapp:updatecart'), {'action': 'update', f'quantity_{self.item.pk}': '1'})
        cart_item = CartItem.objects.get(cart__customer=self.user, menu_item=self.item)
        self.assertEqual(cart_item.quantity, 1)
        response = self.client.post(reverse('myapp:updatecart'), {'action': 'update', f'quantity_{self.item.pk}': '3'})
        cart_item.refresh_from_db()
        self.assertEqual(cart_item.quantity, 3)
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get(reverse('myapp:cart')), 'Soup')
        address = Address.objects.create(
            customer=self.user, recipient_name='Fresh Customer', phone='9876543210',
            address_line='10 Main Street', city='Pune', state='Maharashtra', pincode='411001', is_default=True,
        )
        checkout = self.client.get(reverse('myapp:checkout'))
        self.assertEqual(checkout.status_code, 200)
        order_data = {'address_id': address.pk, 'payment_method': 'cash',
                      'checkout_token': checkout.context['checkout_token']}
        with patch('myapp.views.send_mail'), patch('myapp.views.Path.open', mock_open()):
            response = self.client.post(reverse('myapp:placeorder'), order_data)
        order = Order.objects.get(customer=self.user)
        self.assertRedirects(response, reverse('myapp:thankyou', args=[order.pk]))
        self.assertEqual(order.subtotal, Decimal('300.00'))
        self.assertEqual(order.delivery_fee, Decimal('0.00'))
        self.assertEqual(order.total_amount, Decimal('300.00'))
        self.assertEqual(OrderItem.objects.get(order=order).quantity, 3)
        self.assertFalse(CartItem.objects.filter(cart__customer=self.user).exists())
        other_user = User.objects.create_user('other', password='FreshBitePass123!')
        self.client.force_login(other_user)
        self.assertEqual(self.client.get(reverse('myapp:orderdetail', args=[order.pk])).status_code, 404)

    def test_cart_delete_and_profile_form(self):
        self.client.force_login(self.user)
        self.client.post(reverse('myapp:addcart'), {'item_id': self.item.pk, 'quantity': '1'})
        self.client.post(reverse('myapp:deletecart'), {'item_id': self.item.pk})
        self.assertFalse(CartItem.objects.filter(cart__customer=self.user).exists())
        response = self.client.post(reverse('myapp:profile'), {
            'first_name': 'Changed', 'last_name': 'Name', 'email': self.user.email, 'phone': '1112223333',
        })
        self.assertRedirects(response, reverse('myapp:profile'))
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, 'Changed')
        self.assertEqual(self.user.customer_profile.phone, '1112223333')

    def test_cart_session_is_not_shared_between_accounts(self):
        self.client.force_login(self.user)
        self.client.post(reverse('myapp:addcart'), {'item_id': self.item.pk, 'quantity': '2'})
        second_user = User.objects.create_user('second@example.com', password='FreshBitePass123!')
        self.client.force_login(second_user)
        response = self.client.get(reverse('myapp:cart'))
        self.assertContains(response, 'Your cart is empty')
        self.assertTrue(CartItem.objects.filter(cart__customer=self.user).exists())
        self.assertFalse(CartItem.objects.filter(cart__customer=second_user).exists())


class PhaseFourRestaurantBrowsingTests(TestCase):
    def setUp(self):
        self.available = Restaurant.objects.create(
            name='Copper Spoon', cuisine='Indian', description='Seasonal home cooking',
            address='12 Market Road', city='Pune', phone='1234567890',
        )
        self.unavailable = Restaurant.objects.create(
            name='Blue Noodle', cuisine='Chinese', description='Handmade noodles',
            address='8 River Road', city='Pune', phone='1234567891', is_available=False,
        )
        self.category = MenuCategory.objects.create(restaurant=self.available, name='Mains')
        self.item = MenuItem.objects.create(
            restaurant=self.available, category=self.category, name='Garden Curry',
            description='Vegetable curry', price=Decimal('180.00'), dietary_type='veg',
        )

    def test_homepage_uses_database_records_and_has_browsing_navigation(self):
        response = self.client.get(reverse('myapp:home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Copper Spoon')
        self.assertContains(response, 'Garden Curry')
        self.assertContains(response, reverse('myapp:restaurants'))
        self.assertNotContains(response, 'Blue Noodle')

    def test_empty_homepage_has_professional_empty_state(self):
        MenuItem.objects.all().delete()
        MenuCategory.objects.all().delete()
        Restaurant.objects.all().delete()
        response = self.client.get(reverse('myapp:home'))
        self.assertContains(response, 'No restaurants listed yet')
        self.assertContains(response, 'No available dishes yet')

    def test_listing_search_matches_restaurant_cuisine_and_menu_item(self):
        for query in ('Copper', 'Indian', 'Garden Curry'):
            response = self.client.get(reverse('myapp:restaurants'), {'q': query})
            self.assertContains(response, 'Copper Spoon')
        self.assertNotContains(self.client.get(reverse('myapp:restaurants'), {'q': 'missing'}), 'Copper Spoon')

    def test_cuisine_and_availability_filters_show_real_availability(self):
        response = self.client.get(reverse('myapp:restaurants'), {'cuisine': 'Chinese', 'availability': 'unavailable'})
        self.assertContains(response, 'Blue Noodle')
        self.assertContains(response, 'Not accepting orders')
        self.assertNotContains(response, 'Copper Spoon')

    def test_rating_filter_and_sort_are_only_used_when_reviews_exist(self):
        url = reverse('myapp:restaurants')
        response = self.client.get(url, {'min_rating': '4', 'sort': 'rating'})
        self.assertNotContains(response, 'Minimum rating')
        self.assertNotContains(response, 'value="rating"')

        user = User.objects.create_user('reviewer', password='SecurePass!12345')
        order = Order.objects.create(
            customer=user, restaurant=self.available, status=Order.Status.DELIVERED,
        )
        Review.objects.create(customer=user, restaurant=self.available, order=order, rating=5)
        response = self.client.get(url, {'min_rating': '4', 'sort': 'rating'})
        self.assertContains(response, 'Copper Spoon')
        self.assertContains(response, '5.0')

    def test_restaurant_detail_has_categories_item_facts_and_invalid_id_404(self):
        response = self.client.get(reverse('myapp:restaurant_detail', args=[self.available.pk]))
        self.assertContains(response, '12 Market Road')
        self.assertContains(response, 'Mains')
        self.assertContains(response, 'Garden Curry')
        self.assertContains(response, 'Vegetarian')
        self.assertContains(response, '180.00')
        self.assertEqual(self.client.get(reverse('myapp:restaurant_detail', args=[99999])).status_code, 404)

    def test_unavailable_items_and_restaurants_are_not_orderable(self):
        self.item.is_available = False
        self.item.save(update_fields=('is_available', 'updated_at'))
        response = self.client.get(reverse('myapp:restaurant_detail', args=[self.available.pk]))
        self.assertContains(response, 'Garden Curry')
        self.assertContains(response, 'Unavailable')
        self.assertContains(response, 'Not available to order')
        unavailable_detail = self.client.get(reverse('myapp:restaurant_detail', args=[self.unavailable.pk]))
        self.assertContains(unavailable_detail, 'Currently not accepting orders')
        self.assertNotContains(unavailable_detail, 'View dish')

    def test_pagination_preserves_active_filters_and_empty_results_are_clear(self):
        for index in range(10):
            Restaurant.objects.create(
                name=f'Indian Kitchen {index:02}', cuisine='Indian', description='Indian food',
                address='Test Road', phone=f'12345678{index:02}',
            )
        response = self.client.get(reverse('myapp:restaurants'), {'cuisine': 'Indian', 'availability': 'available'})
        self.assertContains(response, 'Page 1 of 2')
        next_url = response.context['page_obj'].next_page_number()
        page = self.client.get(reverse('myapp:restaurants'), {
            'cuisine': 'Indian', 'availability': 'available', 'page': next_url,
        })
        self.assertContains(page, 'Page 2 of 2')
        self.assertContains(page, 'cuisine=Indian')
        empty = self.client.get(reverse('myapp:restaurants'), {'q': 'not a real restaurant'})
        self.assertContains(empty, 'No restaurants found')

    def test_navigation_actions_follow_user_role(self):
        anonymous = self.client.get(reverse('myapp:home'))
        self.assertContains(anonymous, 'Log in')
        customer = User.objects.create_user('browse-customer', password='SecurePass!12345')
        self.client.force_login(customer)
        self.assertContains(self.client.get(reverse('myapp:home')), 'Cart')
        manager = User.objects.create_user('browse-manager', password='SecurePass!12345')
        RestaurantManagerProfile.objects.create(user=manager, restaurant=self.available)
        self.client.force_login(manager)
        manager_home = self.client.get(reverse('myapp:home'))
        self.assertContains(manager_home, 'Manager dashboard')
        self.assertNotContains(manager_home, 'navbar__cart')
        admin = User.objects.create_superuser('browse-admin', 'admin@example.com', 'SecurePass!12345')
        self.client.force_login(admin)
        self.assertContains(self.client.get(reverse('myapp:home')), 'Platform')

class PhaseFiveCartCheckoutTests(TestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(
            name='Checkout Kitchen', cuisine='Indian', description='Checkout test',
            address='10 Food Road', city='Pune', phone='1234567890',
        )
        self.other_restaurant = Restaurant.objects.create(
            name='Other Kitchen', cuisine='Italian', description='Other checkout test',
            address='11 Food Road', city='Pune', phone='1234567891',
        )
        self.item = MenuItem.objects.create(
            restaurant=self.restaurant, name='Test Plate', description='Test food', price=Decimal('100.00'),
        )
        self.other_item = MenuItem.objects.create(
            restaurant=self.other_restaurant, name='Other Plate', description='Other food', price=Decimal('80.00'),
        )
        self.manager = User.objects.create_user('checkout-manager', password='SecurePass!12345')
        RestaurantManagerProfile.objects.create(user=self.manager, restaurant=self.restaurant)
        self.customer = User.objects.create_user('checkout-customer', password='SecurePass!12345')
        CustomerProfile.objects.create(user=self.customer, phone='9876543210')
        self.address = Address.objects.create(
            customer=self.customer, label='Home', recipient_name='Test Customer', phone='9876543210',
            address_line='20 Main Street', city='Pune', state='Maharashtra', pincode='411001', is_default=True,
        )
        self.client.force_login(self.customer)

    def add_item(self, item=None, quantity=1):
        return self.client.post(reverse('myapp:addcart'), {'item_id': (item or self.item).pk, 'quantity': quantity})

    def checkout_page(self):
        return self.client.get(reverse('myapp:checkout'))

    def place_order(self, checkout, *, address=None, payment='cash'):
        return self.client.post(reverse('myapp:placeorder'), {
            'address_id': (address or self.address).pk, 'payment_method': payment,
            'checkout_token': checkout.context['checkout_token'],
        })

    def test_add_duplicate_update_remove_clear_and_cart_count(self):
        self.add_item(quantity=2)
        self.add_item(quantity=3)
        cart_item = CartItem.objects.get(cart__customer=self.customer, menu_item=self.item)
        self.assertEqual(cart_item.quantity, 5)
        self.assertContains(self.client.get(reverse('myapp:home')), '5</span>')
        self.client.post(reverse('myapp:updatecart'), {f'quantity_{self.item.pk}': '4'})
        cart_item.refresh_from_db()
        self.assertEqual(cart_item.quantity, 4)
        self.client.post(reverse('myapp:deletecart'), {'item_id': self.item.pk})
        self.assertFalse(CartItem.objects.filter(pk=cart_item.pk).exists())
        self.add_item()
        self.client.post(reverse('myapp:clearcart'))
        self.assertFalse(CartItem.objects.filter(cart__customer=self.customer).exists())

    def test_invalid_quantity_and_item_ids_are_rejected_without_cart_mutation(self):
        self.add_item(quantity=2)
        cart_item = CartItem.objects.get(cart__customer=self.customer, menu_item=self.item)
        self.client.post(reverse('myapp:updatecart'), {f'quantity_{self.item.pk}': '0'})
        cart_item.refresh_from_db()
        self.assertEqual(cart_item.quantity, 2)
        self.assertEqual(self.client.post(reverse('myapp:addcart'), {'item_id': 'invalid'}).status_code, 404)
        self.assertEqual(CartItem.objects.filter(cart__customer=self.customer).count(), 1)

    def test_unavailable_item_inactive_restaurant_and_mixed_restaurant_are_blocked(self):
        self.item.is_available = False
        self.item.save(update_fields=('is_available', 'updated_at'))
        self.assertEqual(self.add_item().status_code, 404)
        self.item.is_available = True
        self.item.save(update_fields=('is_available', 'updated_at'))
        self.restaurant.is_active = False
        self.restaurant.save(update_fields=('is_active', 'updated_at'))
        self.assertEqual(self.add_item().status_code, 404)
        self.restaurant.is_active = True
        self.restaurant.save(update_fields=('is_active', 'updated_at'))
        self.add_item(quantity=2)
        response = self.client.post(
            reverse('myapp:addcart'), {'item_id': self.other_item.pk, 'quantity': 1}, follow=True,
        )
        self.assertContains(response, 'Clear your cart before switching restaurants')
        self.assertEqual(CartItem.objects.filter(cart__customer=self.customer).count(), 1)

    def test_empty_checkout_and_foreign_address_rejection(self):
        self.assertRedirects(self.checkout_page(), reverse('myapp:cart'))
        self.add_item()
        checkout = self.checkout_page()
        foreign = User.objects.create_user('foreign-customer', password='SecurePass!12345')
        foreign_address = Address.objects.create(
            customer=foreign, recipient_name='Foreign', phone='1234567890', address_line='Other place',
            city='Pune', state='Maharashtra', pincode='411002', is_default=True,
        )
        response = self.place_order(checkout, address=foreign_address)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(customer=self.customer).exists())
        self.assertTrue(CartItem.objects.filter(cart__customer=self.customer).exists())

    def test_customer_can_add_address_from_checkout_and_return_safely(self):
        checkout_url = reverse('myapp:checkout')
        self.address.delete()
        self.add_item()
        checkout = self.checkout_page()
        self.assertEqual(checkout.status_code, 200)
        self.assertContains(checkout, 'Add delivery address')
        add_url = reverse('myapp:address_add') + f'?next={checkout_url}'
        self.client.get(add_url)
        response = self.client.post(add_url, {
            'next': checkout_url, 'label': 'Office', 'recipient_name': 'Test Customer',
            'phone': '9876543210', 'address_line': '44 Work Street', 'city': 'Pune',
            'state': 'Maharashtra', 'pincode': '411003', 'is_default': 'on',
        })
        self.assertRedirects(response, checkout_url)
        checkout = self.checkout_page()
        self.assertContains(checkout, '44 Work Street')
        self.assertContains(checkout, 'name="address_id"')

    def test_unavailable_cart_item_blocks_checkout_and_preserves_cart(self):
        self.add_item()
        self.item.is_available = False
        self.item.save(update_fields=('is_available', 'updated_at'))
        response = self.checkout_page()
        self.assertRedirects(response, reverse('myapp:cart'))
        response = self.client.get(reverse('myapp:cart'))
        self.assertContains(response, 'Some dishes are unavailable now')
        self.assertFalse(Order.objects.filter(customer=self.customer).exists())

    def test_price_is_recalculated_and_only_cod_is_accepted(self):
        self.add_item(quantity=2)
        self.item.price = Decimal('125.00')
        self.item.save(update_fields=('price', 'updated_at'))
        checkout = self.checkout_page()
        self.assertContains(checkout, '₹250.00')
        response = self.place_order(checkout, payment='online')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(customer=self.customer).exists())
        self.place_order(checkout)
        order = Order.objects.get(customer=self.customer)
        self.assertEqual(order.subtotal, Decimal('250.00'))
        self.assertEqual(OrderItem.objects.get(order=order).price, Decimal('125.00'))

    @override_settings(DINEQUICK_DELIVERY_FEE=Decimal('12.50'))
    def test_order_snapshots_and_clears_cart_on_success(self):
        self.add_item(quantity=2)
        checkout = self.checkout_page()
        response = self.place_order(checkout)
        order = Order.objects.get(customer=self.customer)
        item = OrderItem.objects.get(order=order)
        self.assertRedirects(response, reverse('myapp:thankyou', args=[order.pk]))
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(order.payment_method, Order.PaymentMethod.CASH_ON_DELIVERY)
        self.assertEqual((order.subtotal, order.delivery_fee, order.total_amount),
                         (Decimal('200.00'), Decimal('12.50'), Decimal('212.50')))
        self.assertEqual((item.item_name, item.price, item.quantity), ('Test Plate', Decimal('100.00'), 2))
        self.assertEqual(order.address, self.address.address_line)
        self.assertEqual(OrderStatusHistory.objects.filter(order=order).count(), 1)
        self.assertTrue(Notification.objects.filter(
            order=order, recipient=self.manager, kind=Notification.Kind.ORDER_PLACED,
        ).exists())
        self.assertFalse(CartItem.objects.filter(cart__customer=self.customer).exists())
        confirmation = self.client.get(reverse('myapp:thankyou', args=[order.pk]))
        self.assertContains(confirmation, str(order.order_number))
        self.assertContains(confirmation, 'Test Plate')

    def test_order_failure_rolls_back_and_keeps_cart(self):
        self.add_item()
        checkout = self.checkout_page()
        with patch('myapp.views.OrderItem.objects.create', side_effect=RuntimeError('snapshot failed')):
            with self.assertRaises(RuntimeError):
                self.place_order(checkout)
        self.assertFalse(Order.objects.filter(customer=self.customer).exists())
        self.assertTrue(CartItem.objects.filter(cart__customer=self.customer).exists())

    def test_duplicate_submission_with_same_checkout_token_creates_one_order(self):
        self.add_item()
        checkout = self.checkout_page()
        first = self.place_order(checkout)
        second = self.place_order(checkout)
        order = Order.objects.get(customer=self.customer)
        self.assertEqual(Order.objects.filter(customer=self.customer).count(), 1)
        self.assertRedirects(first, reverse('myapp:thankyou', args=[order.pk]))
        self.assertRedirects(second, reverse('myapp:thankyou', args=[order.pk]))

    def test_managers_cannot_access_customer_cart(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(reverse('myapp:cart')).status_code, 403)
        self.assertEqual(self.client.post(reverse('myapp:clearcart')).status_code, 403)


class PhaseSixOrderLifecycleTests(TestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(
            name='Lifecycle Kitchen', cuisine='Indian', description='Lifecycle tests',
            address='1 Test Street', city='Pune', phone='1234567890',
        )
        self.other_restaurant = Restaurant.objects.create(
            name='Other Lifecycle Kitchen', cuisine='Italian', description='Other restaurant',
            address='2 Test Street', city='Pune', phone='1234567891',
        )
        self.item = MenuItem.objects.create(
            restaurant=self.restaurant, name='Lifecycle Curry', description='Curry', price=Decimal('120.00'),
        )
        self.other_item = MenuItem.objects.create(
            restaurant=self.other_restaurant, name='Lifecycle Pasta', description='Pasta', price=Decimal('110.00'),
        )
        self.customer = User.objects.create_user('lifecycle-customer', password='SecurePass!12345')
        self.other_customer = User.objects.create_user('other-lifecycle-customer', password='SecurePass!12345')
        self.manager = User.objects.create_user('lifecycle-manager', password='SecurePass!12345')
        RestaurantManagerProfile.objects.create(user=self.manager, restaurant=self.restaurant)
        self.other_manager = User.objects.create_user('other-lifecycle-manager', password='SecurePass!12345')
        RestaurantManagerProfile.objects.create(user=self.other_manager, restaurant=self.other_restaurant)

    def make_order(self, *, restaurant=None, customer=None, status=Order.Status.PENDING, index=1):
        restaurant = restaurant or self.restaurant
        customer = customer or self.customer
        item = self.item if restaurant.pk == self.restaurant.pk else self.other_item
        order = Order.objects.create(
            customer=customer, restaurant=restaurant, subtotal=Decimal('120.00'),
            total_amount=Decimal('120.00'), status=status,
            delivery_name=customer.username, phone='9876543210', address='10 Main Road',
            city='Pune', state='Maharashtra', pincode='411001',
        )
        OrderItem.objects.create(order=order, menu_item=item, item_name=item.name, quantity=index, price=item.price)
        OrderStatusHistory.objects.create(order=order, status=status, changed_by=customer)
        return order

    def test_manager_can_advance_each_valid_lifecycle_transition(self):
        order = self.make_order()
        self.client.force_login(self.manager)
        next_statuses = (
            Order.Status.CONFIRMED, Order.Status.PREPARING, Order.Status.READY_FOR_PICKUP,
            Order.Status.OUT_FOR_DELIVERY, Order.Status.DELIVERED,
        )
        for status in next_statuses:
            response = self.client.post(
                reverse('myapp:manager_update_order_status', args=[order.pk]), {'status': status},
            )
            self.assertRedirects(response, reverse('myapp:manager_order_detail', args=[order.pk]))
            order.refresh_from_db()
            self.assertEqual(order.status, status)
        self.assertEqual(OrderStatusHistory.objects.filter(order=order).count(), 6)
        self.assertEqual(Notification.objects.filter(order=order, recipient=self.customer).count(), 5)

    def test_invalid_manager_transition_does_not_change_order_or_create_notification(self):
        order = self.make_order()
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse('myapp:manager_update_order_status', args=[order.pk]),
            {'status': Order.Status.PREPARING}, follow=True,
        )
        self.assertContains(response, 'cannot move from Pending to Preparing')
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(Notification.objects.filter(order=order).count(), 0)
        self.assertEqual(OrderStatusHistory.objects.filter(order=order).count(), 1)

    def test_manager_rejection_requires_reason_and_records_it(self):
        order = self.make_order()
        self.client.force_login(self.manager)
        update_url = reverse('myapp:manager_update_order_status', args=[order.pk])
        self.client.post(update_url, {'status': Order.Status.REJECTED})
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertFalse(Notification.objects.filter(order=order).exists())
        self.client.post(update_url, {'status': Order.Status.REJECTED, 'reason': 'Kitchen is closed'}, follow=True)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.REJECTED)
        history = OrderStatusHistory.objects.filter(order=order).latest('created_at')
        self.assertEqual(history.reason, 'Kitchen is closed')
        notification = Notification.objects.get(order=order, recipient=self.customer)
        self.assertIn('Kitchen is closed', notification.message)
        self.assertEqual(self.client.post(update_url, {'status': Order.Status.CONFIRMED}).status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.REJECTED)
        self.assertEqual(Notification.objects.filter(order=order).count(), 1)

    def test_customer_can_cancel_only_own_pending_or_confirmed_orders(self):
        pending = self.make_order()
        self.client.force_login(self.customer)
        response = self.client.post(reverse('myapp:customer_cancel_order', args=[pending.pk]), {'reason': 'Changed plans'})
        self.assertRedirects(response, reverse('myapp:orderdetail', args=[pending.pk]))
        pending.refresh_from_db()
        self.assertEqual(pending.status, Order.Status.CANCELLED)
        self.assertEqual(OrderStatusHistory.objects.filter(order=pending).latest('created_at').reason, 'Changed plans')
        self.assertTrue(Notification.objects.filter(order=pending, recipient=self.customer,
                                                    kind=Notification.Kind.ORDER_CANCELLED).exists())
        self.assertTrue(Notification.objects.filter(order=pending, recipient=self.manager,
                                                    kind=Notification.Kind.ORDER_CANCELLED).exists())
        self.assertEqual(self.client.post(reverse('myapp:customer_cancel_order', args=[pending.pk])).status_code, 302)
        self.assertEqual(Notification.objects.filter(order=pending, kind=Notification.Kind.ORDER_CANCELLED).count(), 2)

        confirmed = self.make_order()
        transition_order(order_id=confirmed.pk, actor=self.manager, new_status=Order.Status.CONFIRMED)
        response = self.client.post(reverse('myapp:customer_cancel_order', args=[confirmed.pk]))
        self.assertEqual(response.status_code, 302)
        confirmed.refresh_from_db()
        self.assertEqual(confirmed.status, Order.Status.CANCELLED)

    def test_customer_cannot_cancel_later_or_foreign_orders(self):
        preparing = self.make_order(status=Order.Status.PREPARING)
        delivered = self.make_order(status=Order.Status.DELIVERED)
        foreign = self.make_order(customer=self.other_customer)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.post(reverse('myapp:customer_cancel_order', args=[preparing.pk])).status_code, 302)
        self.assertEqual(self.client.post(reverse('myapp:customer_cancel_order', args=[delivered.pk])).status_code, 302)
        self.assertEqual(self.client.post(reverse('myapp:customer_cancel_order', args=[foreign.pk])).status_code, 404)
        preparing.refresh_from_db()
        delivered.refresh_from_db()
        self.assertEqual(preparing.status, Order.Status.PREPARING)
        self.assertEqual(delivered.status, Order.Status.DELIVERED)
        self.assertFalse(Notification.objects.filter(order__in=[preparing, delivered, foreign]).exists())

    def test_manager_orders_dashboard_filters_paginates_and_scopes_to_assignment(self):
        orders = [self.make_order(index=index + 1) for index in range(16)]
        other = self.make_order(restaurant=self.other_restaurant)
        self.client.force_login(self.manager)
        dashboard = self.client.get(reverse('myapp:manager_dashboard'))
        self.assertContains(dashboard, 'Manage orders')
        self.assertContains(dashboard, '>16</span>')
        response = self.client.get(reverse('myapp:manager_orders'))
        self.assertContains(response, 'Page 1 of 2')
        self.assertNotContains(response, str(other.order_number))
        page_two = self.client.get(reverse('myapp:manager_orders'), {'page': 2})
        self.assertContains(page_two, 'Page 2 of 2')
        by_number = self.client.get(reverse('myapp:manager_orders'), {'order_number': str(orders[4].order_number)})
        self.assertEqual(by_number.context['paginator'].count, 1)
        by_status = self.client.get(reverse('myapp:manager_orders'), {'status': Order.Status.PENDING})
        self.assertEqual(by_status.context['paginator'].count, 16)
        by_date = self.client.get(reverse('myapp:manager_orders'), {'date': orders[0].created_at.date().isoformat()})
        self.assertGreaterEqual(by_date.context['paginator'].count, 16)

    def test_manager_order_detail_and_updates_are_restaurant_scoped(self):
        own_order = self.make_order()
        foreign_order = self.make_order(restaurant=self.other_restaurant)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(reverse('myapp:manager_order_detail', args=[own_order.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('myapp:manager_order_detail', args=[foreign_order.pk])).status_code, 404)
        self.assertEqual(self.client.post(
            reverse('myapp:manager_update_order_status', args=[foreign_order.pk]),
            {'status': Order.Status.CONFIRMED},
        ).status_code, 404)
        own_order.refresh_from_db()
        self.assertEqual(own_order.status, Order.Status.PENDING)

    def test_customer_order_tracking_and_ownership(self):
        own_order = self.make_order()
        foreign_order = self.make_order(customer=self.other_customer)
        self.client.force_login(self.customer)
        detail = self.client.get(reverse('myapp:orderdetail', args=[own_order.pk]))
        self.assertContains(detail, str(own_order.order_number))
        self.assertContains(detail, 'waiting for the restaurant to review it')
        self.assertContains(detail, 'Cancel order')
        self.assertEqual(self.client.get(reverse('myapp:orderdetail', args=[foreign_order.pk])).status_code, 404)
        history = self.client.get(reverse('myapp:myorders'))
        self.assertContains(history, str(own_order.order_number))
        self.assertNotContains(history, str(foreign_order.order_number))


class PhaseSevenEightReviewNotificationTests(TestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(
            name='Review Kitchen', cuisine='Indian', description='Good meals',
            address='10 Main Street', phone='1234567890',
        )
        self.other_restaurant = Restaurant.objects.create(
            name='Other Review Kitchen', cuisine='Italian', description='Other meals',
            address='20 Main Street', phone='1234567891',
        )
        self.customer = User.objects.create_user('review-customer', password='SecurePass!12345')
        self.other_customer = User.objects.create_user('other-review-customer', password='SecurePass!12345')
        self.manager = User.objects.create_user('review-manager', password='SecurePass!12345')
        self.other_manager = User.objects.create_user('other-review-manager', password='SecurePass!12345')
        RestaurantManagerProfile.objects.create(user=self.manager, restaurant=self.restaurant)
        RestaurantManagerProfile.objects.create(user=self.other_manager, restaurant=self.other_restaurant)

    def make_order(self, customer=None, restaurant=None, status=Order.Status.DELIVERED):
        customer = customer or self.customer
        restaurant = restaurant or self.restaurant
        order = Order.objects.create(
            customer=customer, restaurant=restaurant, status=status,
            subtotal=Decimal('30.00'), total_amount=Decimal('30.00'),
        )
        OrderItem.objects.create(order=order, item_name='Test meal', quantity=1, price=Decimal('30.00'))
        return order

    def test_review_requires_eligible_delivered_order_and_nonempty_valid_fields(self):
        self.client.force_login(self.customer)
        response = self.client.post(reverse('myapp:review_add', args=[self.restaurant.pk]), {
            'rating': '5', 'comment': 'Nice meal',
        })
        self.assertRedirects(response, reverse('myapp:restaurant_detail', args=[self.restaurant.pk]))
        self.assertEqual(Review.objects.count(), 0)

        self.make_order(status=Order.Status.PENDING)
        response = self.client.get(reverse('myapp:review_add', args=[self.restaurant.pk]))
        self.assertRedirects(response, reverse('myapp:restaurant_detail', args=[self.restaurant.pk]))
        self.make_order()
        response = self.client.post(reverse('myapp:review_add', args=[self.restaurant.pk]), {
            'rating': '5', 'comment': '   ',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Review.objects.count(), 0)
        response = self.client.post(reverse('myapp:review_add', args=[self.restaurant.pk]), {
            'rating': '6', 'comment': 'Great',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Review.objects.count(), 0)

    def test_customer_can_create_edit_and_delete_only_own_review(self):
        order = self.make_order()
        self.client.force_login(self.customer)
        response = self.client.post(reverse('myapp:review_add', args=[self.restaurant.pk]), {
            'rating': '4', 'comment': 'Fresh and tasty',
        })
        self.assertRedirects(response, reverse('myapp:restaurant_detail', args=[self.restaurant.pk]))
        review = Review.objects.get(customer=self.customer, restaurant=self.restaurant)
        self.assertEqual(review.order, order)
        self.assertEqual(Notification.objects.filter(recipient=self.manager, kind=Notification.Kind.REVIEW_RECEIVED).count(), 1)
        self.assertContains(self.client.get(reverse('myapp:restaurant_detail', args=[self.restaurant.pk])), 'Your review')

        response = self.client.post(reverse('myapp:review_edit', args=[review.pk]), {
            'rating': '5', 'comment': 'Updated after another visit',
        })
        self.assertRedirects(response, reverse('myapp:restaurant_detail', args=[self.restaurant.pk]))
        review.refresh_from_db()
        self.assertEqual(review.rating, 5)
        self.assertEqual(Notification.objects.filter(recipient=self.manager, kind=Notification.Kind.REVIEW_RECEIVED).count(), 1)

        self.client.force_login(self.other_customer)
        self.assertEqual(self.client.get(reverse('myapp:review_edit', args=[review.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('myapp:review_delete', args=[review.pk])).status_code, 404)
        self.client.force_login(self.customer)
        self.assertRedirects(
            self.client.post(reverse('myapp:review_delete', args=[review.pk])),
            reverse('myapp:restaurant_detail', args=[self.restaurant.pk]),
        )
        self.assertFalse(Review.objects.filter(pk=review.pk).exists())

    def test_one_review_per_customer_restaurant_and_manager_reviews_are_scoped(self):
        order = self.make_order()
        review = Review.objects.create(
            customer=self.customer, restaurant=self.restaurant, order=order,
            rating=4, comment='Good food',
        )
        self.client.force_login(self.customer)
        self.assertRedirects(
            self.client.get(reverse('myapp:review_add', args=[self.restaurant.pk])),
            reverse('myapp:restaurant_detail', args=[self.restaurant.pk]),
        )
        self.client.force_login(self.manager)
        response = self.client.get(reverse('myapp:manager_reviews'))
        self.assertContains(response, 'Good food')
        self.assertContains(response, '1 review')
        self.client.force_login(self.other_manager)
        self.assertNotContains(self.client.get(reverse('myapp:manager_reviews')), 'Good food')

    def test_notification_inbox_read_actions_are_recipient_scoped(self):
        order = self.make_order()
        first = Notification.objects.create(
            recipient=self.customer, order=order, kind=Notification.Kind.ORDER_DELIVERED,
            title='Delivered', message='Your order was delivered.',
        )
        foreign = Notification.objects.create(
            recipient=self.other_customer, order=order, kind=Notification.Kind.ORDER_DELIVERED,
            title='Other notice', message='Private notice.',
        )
        self.client.force_login(self.customer)
        self.assertContains(self.client.get(reverse('myapp:notifications')), 'Delivered')
        self.client.post(reverse('myapp:notification_mark_read', args=[foreign.pk]))
        foreign.refresh_from_db()
        self.assertFalse(foreign.is_read)
        self.client.post(reverse('myapp:notifications_mark_all_read'))
        first.refresh_from_db()
        self.assertTrue(first.is_read)
        self.assertContains(self.client.get(reverse('myapp:home')), 'Notifications')

    def test_manager_dashboard_includes_restaurant_statistics_and_reviews_link(self):
        order = self.make_order()
        Review.objects.create(customer=self.customer, restaurant=self.restaurant, order=order, rating=5, comment='Excellent')
        self.client.force_login(self.manager)
        response = self.client.get(reverse('myapp:manager_dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Reviews (1)')
        self.assertContains(response, '5.0 / 5')
        self.assertContains(response, 'Delivered sales')


class PhaseThreeManagementTests(TestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(
            name='Phase Three Kitchen', cuisine='Indian', description='Original description',
            address='1 Main Road', city='Pune', phone='1234567890',
        )
        self.other_restaurant = Restaurant.objects.create(
            name='Other Phase Kitchen', cuisine='Italian', description='Other description',
            address='2 Main Road', city='Pune', phone='1234567891',
        )
        self.manager = User.objects.create_user('phase-manager', password='SecurePass!12345')
        RestaurantManagerProfile.objects.create(user=self.manager, restaurant=self.restaurant)
        self.other_manager = User.objects.create_user('other-manager', password='SecurePass!12345')
        RestaurantManagerProfile.objects.create(user=self.other_manager, restaurant=self.other_restaurant)
        self.customer = User.objects.create_user('phase-customer', password='SecurePass!12345')
        self.category = MenuCategory.objects.create(restaurant=self.restaurant, name='Mains')
        self.other_category = MenuCategory.objects.create(restaurant=self.other_restaurant, name='Mains')
        self.item = MenuItem.objects.create(
            restaurant=self.restaurant, category=self.category, name='Curry', description='Warm curry',
            price=Decimal('120.00'),
        )
        self.other_item = MenuItem.objects.create(
            restaurant=self.other_restaurant, category=self.other_category, name='Pasta',
            description='Tomato pasta', price=Decimal('95.00'),
        )

    def test_manager_can_edit_assigned_restaurant_but_not_ownership_or_approval(self):
        self.client.force_login(self.manager)
        url = reverse('myapp:manager_restaurant', args=[self.restaurant.pk])
        response = self.client.post(url, {
            'name': 'Updated Kitchen', 'description': 'Updated description', 'cuisine': 'Thai',
            'address': '3 Main Road', 'city': 'Mumbai', 'phone': '1234567890', 'is_available': '',
            'is_active': '',
        })
        self.assertRedirects(response, url)
        self.restaurant.refresh_from_db()
        self.assertEqual(self.restaurant.name, 'Updated Kitchen')
        self.assertFalse(self.restaurant.is_available)
        self.assertTrue(self.restaurant.is_active)
        self.assertEqual(self.restaurant.manager_profile.user_id, self.manager.pk)

    def test_manager_cannot_edit_another_restaurant(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse('myapp:manager_restaurant', args=[self.other_restaurant.pk]))
        self.assertEqual(response.status_code, 404)

    def test_category_crud_is_scoped_and_duplicate_is_rejected(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse('myapp:manager_category_add'), {'name': 'Mains', 'sort_order': 0, 'is_active': 'on'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(MenuCategory.objects.filter(restaurant=self.restaurant, name__iexact='Mains').count(), 1)
        response = self.client.post(reverse('myapp:manager_category_add'), {'name': 'Desserts', 'sort_order': 2, 'is_active': 'on'})
        self.assertRedirects(response, reverse('myapp:manager_categories'))
        dessert = MenuCategory.objects.get(restaurant=self.restaurant, name='Desserts')
        response = self.client.post(reverse('myapp:manager_category_edit', args=[dessert.pk]), {
            'name': 'Sweets', 'sort_order': 1, 'is_active': 'on',
        })
        self.assertRedirects(response, reverse('myapp:manager_categories'))
        dessert.refresh_from_db()
        self.assertEqual(dessert.name, 'Sweets')
        self.assertEqual(self.client.post(reverse('myapp:manager_category_edit', args=[self.other_category.pk]), {}).status_code, 404)
        self.assertEqual(self.client.post(reverse('myapp:manager_category_delete', args=[self.other_category.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('myapp:manager_category_delete', args=[self.category.pk])).status_code, 302)
        self.assertTrue(MenuCategory.objects.filter(pk=self.category.pk).exists())

    def test_menu_item_crud_price_category_and_restaurant_scoping(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse('myapp:manager_menu_item_add'), {
            'name': 'Zero price', 'description': 'Invalid', 'price': '0', 'category': self.category.pk,
            'dietary_type': 'veg', 'is_available': 'on',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(MenuItem.objects.filter(name='Zero price').exists())
        response = self.client.post(reverse('myapp:manager_menu_item_add'), {
            'name': 'Pudding', 'description': 'Sweet', 'price': '75.25', 'category': self.category.pk,
            'dietary_type': 'veg', 'is_available': 'on',
        })
        self.assertRedirects(response, reverse('myapp:manager_menu_items'))
        item = MenuItem.objects.get(name='Pudding')
        self.assertEqual(item.restaurant_id, self.restaurant.pk)
        self.assertEqual(item.price, Decimal('75.25'))
        response = self.client.post(reverse('myapp:manager_menu_item_edit', args=[item.pk]), {
            'name': 'Updated pudding', 'description': 'Updated', 'price': '80.00',
            'category': self.other_category.pk, 'dietary_type': 'veg', 'is_available': '',
        })
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.name, 'Pudding')
        self.assertTrue(item.is_available)
        self.assertEqual(self.client.post(reverse('myapp:manager_menu_item_edit', args=[self.other_item.pk]), {
            'name': 'Changed', 'description': 'Changed', 'price': '140', 'category': self.category.pk,
            'dietary_type': 'veg', 'is_available': 'on',
        }).status_code, 404)
        self.assertEqual(self.client.post(reverse('myapp:manager_menu_item_delete', args=[self.item.pk])).status_code, 302)
        self.assertFalse(MenuItem.objects.filter(pk=self.item.pk).exists())

    def test_image_upload_validation_rejects_non_image(self):
        self.client.force_login(self.manager)
        upload = SimpleUploadedFile('not-image.png', b'this is not an image', content_type='image/png')
        response = self.client.post(reverse('myapp:manager_menu_item_add'), {
            'name': 'Bad image', 'description': 'Dish', 'price': '10.00', 'category': self.category.pk,
            'dietary_type': 'veg', 'is_available': 'on', 'image': upload,
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(MenuItem.objects.filter(name='Bad image').exists())

    def test_customer_cannot_access_manager_crud_and_public_ordering_obeys_availability(self):
        self.client.force_login(self.customer)
        urls = [reverse('myapp:manager_dashboard'), reverse('myapp:manager_categories'),
                reverse('myapp:manager_menu_items'), reverse('myapp:manager_restaurant', args=[self.restaurant.pk])]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        response = self.client.get(reverse('myapp:restaurant_detail', args=[self.restaurant.pk]))
        self.assertContains(response, 'Curry')
        self.assertEqual(self.client.get(reverse('myapp:menu'), {'restaurant': self.restaurant.pk, 'category': self.category.pk}).status_code, 200)
        self.item.is_available = False
        self.item.save(update_fields=('is_available', 'updated_at'))
        response = self.client.get(reverse('myapp:restaurant_detail', args=[self.restaurant.pk]))
        self.assertContains(response, 'Unavailable')
        response = self.client.post(reverse('myapp:addcart'), {'item_id': self.item.pk, 'quantity': 1})
        self.assertEqual(response.status_code, 404)
        self.restaurant.is_available = False
        self.restaurant.save(update_fields=('is_available', 'updated_at'))
        unavailable_detail = self.client.get(reverse('myapp:restaurant_detail', args=[self.restaurant.pk]))
        self.assertEqual(unavailable_detail.status_code, 200)
        self.assertContains(unavailable_detail, 'Currently not accepting orders')
        self.assertNotContains(unavailable_detail, 'Add to Cart')

    def test_non_manager_cannot_create_or_change_manager_owned_data(self):
        self.client.force_login(self.other_manager)
        self.assertEqual(self.client.post(reverse('myapp:manager_menu_item_edit', args=[self.item.pk]), {}).status_code, 404)
        self.assertEqual(self.client.post(reverse('myapp:manager_category_edit', args=[self.category.pk]), {}).status_code, 404)


class PhaseOneModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('model@example.com', password='ModelTestPass123!')
        self.restaurant = Restaurant.objects.create(
            name='Model Kitchen', cuisine='Indian', description='Test kitchen',
            address='1 Test Street', phone='1234567890', city='Pune',
        )
        self.category = MenuCategory.objects.create(restaurant=self.restaurant, name='Mains')
        self.item = MenuItem.objects.create(
            restaurant=self.restaurant, category=self.category, name='Test curry',
            description='A test dish', price=Decimal('125.00'),
        )

    def test_new_profiles_receive_automatic_timestamps(self):
        profile = CustomerProfile.objects.create(user=self.user, phone='1234567890')
        created_at = profile.created_at
        self.assertIsNotNone(created_at)
        self.assertIsNotNone(profile.updated_at)

        profile.phone = '0987654321'
        profile.save()
        profile.refresh_from_db()
        self.assertGreaterEqual(profile.updated_at, created_at)

    def test_category_names_are_unique_per_restaurant(self):
        with self.assertRaises(ValidationError):
            MenuCategory(restaurant=self.restaurant, name='Mains').full_clean()

        other = Restaurant.objects.create(
            name='Other Kitchen', cuisine='Italian', description='Other test kitchen',
            address='2 Test Street', phone='1234567891',
        )
        self.assertTrue(MenuCategory.objects.create(restaurant=other, name='Mains').pk)

    def test_cart_rejects_duplicate_item_rows(self):
        cart = Cart.objects.create(customer=self.user, restaurant=self.restaurant)
        CartItem.objects.create(cart=cart, menu_item=self.item, quantity=1)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CartItem.objects.create(cart=cart, menu_item=self.item, quantity=2)

    def test_cart_item_validation_rejects_another_restaurant(self):
        cart = Cart.objects.create(customer=self.user, restaurant=self.restaurant)
        other_restaurant = Restaurant.objects.create(
            name='Other Kitchen', cuisine='Italian', description='Other test kitchen',
            address='2 Test Street', phone='1234567891',
        )
        other_item = MenuItem.objects.create(
            restaurant=other_restaurant, name='Pasta', description='Test pasta', price=Decimal('100.00'),
        )
        with self.assertRaises(ValidationError):
            CartItem(cart=cart, menu_item=other_item, quantity=1).full_clean()

    def test_review_requires_a_delivered_order_for_same_customer_and_restaurant(self):
        order = Order.objects.create(
            customer=self.user, restaurant=self.restaurant, total_amount=Decimal('125.00'),
        )
        review = Review(customer=self.user, restaurant=self.restaurant, order=order, rating=5)
        with self.assertRaises(ValidationError):
            review.full_clean()

        order.status = Order.Status.DELIVERED
        order.save(update_fields=('status', 'updated_at'))
        review.full_clean()

    def test_order_item_keeps_name_snapshot_after_menu_item_deletion(self):
        order = Order.objects.create(
            customer=self.user, restaurant=self.restaurant, total_amount=Decimal('125.00'),
        )
        order_item = OrderItem.objects.create(order=order, menu_item=self.item, quantity=1, price=self.item.price)
        self.assertEqual(order_item.item_name, self.item.name)

        self.item.delete()
        order_item.refresh_from_db()
        self.assertIsNone(order_item.menu_item)
        self.assertEqual(order_item.item_name, 'Test curry')

    def test_negative_menu_price_is_rejected_by_model_validation(self):
        item = MenuItem(
            restaurant=self.restaurant, category=self.category, name='Invalid dish',
            description='Invalid price', price=Decimal('-1.00'),
        )
        with self.assertRaises(ValidationError):
            item.full_clean()


class CustomerProfileTimestampMigrationTests(TransactionTestCase):
    migrate_from = ('myapp', '0006_restaurant_is_active')
    migrate_to = ('myapp', '0008_alter_address_created_at_alter_address_updated_at_and_more')

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps

        User = old_apps.get_model('auth', 'User')
        Restaurant = old_apps.get_model('myapp', 'Restaurant')
        MenuItem = old_apps.get_model('myapp', 'MenuItem')
        CustomerProfile = old_apps.get_model('myapp', 'CustomerProfile')
        Order = old_apps.get_model('myapp', 'Order')
        OrderItem = old_apps.get_model('myapp', 'OrderItem')

        user = User.objects.create(username='migration-customer', password='!')
        restaurant = Restaurant.objects.create(
            name='Migration Kitchen', cuisine='Indian', description='Migration test',
            address='3 Test Street', phone='1234567892',
        )
        menu_item = MenuItem.objects.create(
            restaurant=restaurant, name='Migration curry', category='Migration mains',
            description='Old category label', price=Decimal('80.00'),
        )
        CustomerProfile.objects.create(user=user, phone='1234567893')
        order = Order.objects.create(customer=user, restaurant=restaurant, total_amount=Decimal('80.00'))
        OrderItem.objects.create(order=order, menu_item=menu_item, quantity=1, price=Decimal('80.00'))

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])
        self.new_apps = executor.loader.project_state([self.migrate_to]).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_existing_profile_gets_deterministic_timestamp_and_data_is_preserved(self):
        CustomerProfile = self.new_apps.get_model('myapp', 'CustomerProfile')
        MenuItem = self.new_apps.get_model('myapp', 'MenuItem')
        OrderItem = self.new_apps.get_model('myapp', 'OrderItem')

        profile = CustomerProfile.objects.get(user__username='migration-customer')
        expected = datetime(2000, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(profile.created_at, expected)
        self.assertEqual(profile.updated_at, expected)

        item = MenuItem.objects.get(name='Migration curry')
        self.assertEqual(item.category.name, 'Migration mains')
        snapshot = OrderItem.objects.get(order__customer__username='migration-customer')
        self.assertEqual(snapshot.item_name, 'Migration curry')


class PhaseTwoAuthProfileRoleTests(TestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(
            name='Role Kitchen', cuisine='Indian', description='Role test restaurant',
            address='10 Role Road', phone='1234567890', city='Pune',
        )
        self.other_restaurant = Restaurant.objects.create(
            name='Other Role Kitchen', cuisine='Italian', description='Another restaurant',
            address='11 Role Road', phone='1234567891', city='Pune',
        )

    def register(self, **overrides):
        data = {
            'username': 'customer-one',
            'full_name': 'Casey Customer',
            'email': 'casey@example.com',
            'phone': '+1 234 567 8901',
            'password1': 'StrongerPassword!938',
            'password2': 'StrongerPassword!938',
        }
        data.update(overrides)
        return self.client.post(reverse('myapp:register'), data)

    def make_customer(self, username='customer-one', email='casey@example.com'):
        user = User.objects.create_user(username=username, email=email, password='StrongerPassword!938')
        CustomerProfile.objects.create(user=user, phone='1234567890')
        return user

    def test_registration_hashes_password_creates_customer_profile_and_logs_in(self):
        response = self.register()
        self.assertRedirects(response, reverse('myapp:home'))
        user = User.objects.get(username='customer-one')
        self.assertTrue(user.check_password('StrongerPassword!938'))
        self.assertNotEqual(user.password, 'StrongerPassword!938')
        self.assertEqual(user.customer_profile.phone, '+1 234 567 8901')
        self.assertEqual(response.wsgi_request.user, user)

    def test_registration_rejects_duplicate_username_and_email_case_insensitively(self):
        self.make_customer()
        duplicate_username = self.register(username='CUSTOMER-ONE', email='other@example.com')
        self.assertEqual(duplicate_username.status_code, 200)
        self.assertContains(duplicate_username, 'username is already in use')

        duplicate_email = self.register(username='customer-two', email='CASEY@example.com')
        self.assertEqual(duplicate_email.status_code, 200)
        self.assertContains(duplicate_email, 'already uses that email')

    def test_registration_rejects_mismatched_or_weak_passwords(self):
        mismatch = self.register(password2='DifferentPassword!124')
        self.assertEqual(mismatch.status_code, 200)
        self.assertContains(mismatch, 'password fields')

        weak = self.register(password1='password', password2='password')
        self.assertEqual(weak.status_code, 200)
        self.assertContains(weak, 'This password')

    def test_login_accepts_username_or_email_and_rejects_invalid_credentials(self):
        user = self.make_customer()
        by_username = self.client.post(reverse('myapp:login'), {
            'username': user.username, 'password': 'StrongerPassword!938',
        })
        self.assertRedirects(by_username, reverse('myapp:home'))
        self.client.post(reverse('myapp:logout'))

        by_email = self.client.post(reverse('myapp:login'), {
            'username': user.email.upper(), 'password': 'StrongerPassword!938',
        })
        self.assertRedirects(by_email, reverse('myapp:home'))
        self.client.post(reverse('myapp:logout'))

        invalid = self.client.post(reverse('myapp:login'), {
            'username': user.username, 'password': 'incorrect',
        })
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, 'is incorrect')

    def test_login_redirects_manager_and_platform_admin_to_their_dashboards(self):
        manager = User.objects.create_user('role-manager', password='StrongerPassword!938')
        RestaurantManagerProfile.objects.create(user=manager, restaurant=self.restaurant)
        response = self.client.post(reverse('myapp:login'), {
            'username': manager.username, 'password': 'StrongerPassword!938',
        })
        self.assertRedirects(response, reverse('myapp:manager_dashboard'))

        self.client.post(reverse('myapp:logout'))
        admin = User.objects.create_superuser('role-admin', 'role-admin@example.com', 'StrongerPassword!938')
        response = self.client.post(reverse('myapp:login'), {
            'username': admin.username, 'password': 'StrongerPassword!938',
        })
        self.assertRedirects(response, reverse('myapp:platform_dashboard'))

    def test_logout_requires_post_and_ends_session(self):
        user = self.make_customer()
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('myapp:logout')).status_code, 405)
        response = self.client.post(reverse('myapp:logout'))
        self.assertRedirects(response, reverse('myapp:home'))
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_customer_can_view_and_update_only_own_profile(self):
        user = self.make_customer()
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('myapp:profile')).status_code, 200)
        response = self.client.post(reverse('myapp:profile_edit'), {
            'first_name': 'Casey', 'last_name': 'Updated', 'email': 'updated@example.com', 'phone': '2223334444',
        })
        self.assertRedirects(response, reverse('myapp:profile'))
        user.refresh_from_db()
        self.assertEqual(user.get_full_name(), 'Casey Updated')
        self.assertEqual(user.email, 'updated@example.com')
        self.assertEqual(user.customer_profile.phone, '2223334444')

    def test_customer_address_crud_default_and_ownership(self):
        user = self.make_customer()
        other_user = self.make_customer('customer-two', 'second@example.com')
        self.client.force_login(user)

        address_data = {
            'label': 'Home', 'recipient_name': 'Casey Customer', 'phone': '1234567890',
            'address_line': '12 Main Street', 'city': 'Pune', 'state': 'Maharashtra',
            'pincode': '411001', 'is_default': 'on',
        }
        created = self.client.post(reverse('myapp:address_add'), address_data)
        self.assertRedirects(created, reverse('myapp:address_list'))
        first = Address.objects.get(customer=user)
        self.assertTrue(first.is_default)

        second_data = {**address_data, 'label': 'Office', 'address_line': '13 Market Road', 'is_default': ''}
        self.client.post(reverse('myapp:address_add'), second_data)
        second = Address.objects.get(customer=user, label='Office')
        self.assertFalse(second.is_default)

        changed = {**second_data, 'label': 'Office', 'recipient_name': 'Casey C', 'is_default': 'on'}
        response = self.client.post(reverse('myapp:address_edit', args=[second.pk]), changed)
        self.assertRedirects(response, reverse('myapp:address_list'))
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(first.is_default)
        self.assertTrue(second.is_default)

        foreign_address = Address.objects.create(
            customer=other_user, recipient_name='Other customer', phone='1234567891',
            address_line='99 Other Road', city='Pune', state='Maharashtra', pincode='411002',
            is_default=True,
        )
        self.assertEqual(self.client.get(reverse('myapp:address_edit', args=[foreign_address.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('myapp:address_delete', args=[foreign_address.pk])).status_code, 404)
        self.assertTrue(Address.objects.filter(pk=foreign_address.pk).exists())

        deleted = self.client.post(reverse('myapp:address_delete', args=[second.pk]))
        self.assertRedirects(deleted, reverse('myapp:address_list'))
        first.refresh_from_db()
        self.assertTrue(first.is_default)

    def test_customer_cannot_access_manager_dashboard_or_addresses_as_manager(self):
        customer = self.make_customer()
        self.client.force_login(customer)
        self.assertEqual(self.client.get(reverse('myapp:manager_dashboard')).status_code, 403)
        self.assertEqual(self.client.get(reverse('myapp:address_list')).status_code, 200)

    def test_manager_dashboard_is_scoped_to_assigned_restaurant(self):
        manager = User.objects.create_user('manager-one', password='StrongerPassword!938')
        RestaurantManagerProfile.objects.create(user=manager, restaurant=self.restaurant)
        self.client.force_login(manager)
        response = self.client.get(reverse('myapp:manager_dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.restaurant.name)
        self.assertNotContains(response, self.other_restaurant.name)
        self.assertEqual(
            self.client.get(reverse('myapp:manager_restaurant', args=[self.other_restaurant.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse('myapp:manager_restaurant', args=[self.restaurant.pk])).status_code,
            200,
        )

    def test_platform_admin_can_assign_manager_and_manage_accounts_and_approvals(self):
        user = self.make_customer()
        admin = User.objects.create_superuser('platform-admin', 'admin@example.com', 'AdminStrongPass!938')
        self.client.force_login(admin)
        self.assertEqual(self.client.get(reverse('myapp:platform_dashboard')).status_code, 200)

        assignment = self.client.post(reverse('myapp:platform_assign_manager'), {
            'user': user.pk, 'restaurant': self.restaurant.pk,
        })
        self.assertRedirects(assignment, reverse('myapp:platform_dashboard'))
        self.assertEqual(user.restaurant_manager_profile.restaurant, self.restaurant)

        user_action = self.client.post(reverse('myapp:platform_user_status', args=[user.pk]), {'action': 'deactivate'})
        self.assertRedirects(user_action, reverse('myapp:platform_dashboard'))
        user.refresh_from_db()
        self.assertFalse(user.is_active)

        restaurant_action = self.client.post(
            reverse('myapp:platform_restaurant_status', args=[self.restaurant.pk]), {'action': 'deactivate'},
        )
        self.assertRedirects(restaurant_action, reverse('myapp:platform_dashboard'))
        self.restaurant.refresh_from_db()
        self.assertFalse(self.restaurant.is_active)

    def test_manager_and_customer_are_denied_platform_admin_actions(self):
        customer = self.make_customer()
        self.client.force_login(customer)
        self.assertEqual(self.client.get(reverse('myapp:platform_dashboard')).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('myapp:platform_restaurant_status', args=[self.restaurant.pk]),
                             {'action': 'deactivate'}).status_code,
            403,
        )

        manager = User.objects.create_user('manager-two', password='StrongerPassword!938')
        RestaurantManagerProfile.objects.create(user=manager, restaurant=self.restaurant)
        self.client.force_login(manager)
        self.assertEqual(self.client.get(reverse('myapp:platform_dashboard')).status_code, 403)

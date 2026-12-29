from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.core.validators import RegexValidator
from django.core.exceptions import ValidationError
from PIL import Image, UnidentifiedImageError

from .models import Address, CustomerProfile, MenuCategory, MenuItem, Restaurant, RestaurantManagerProfile, Review


PHONE_VALIDATOR = RegexValidator(
    regex=r'^[0-9+()\- ]{7,20}$',
    message='Enter a phone number using 7–20 digits, spaces or +()- characters.',
)


class CustomerRegistrationForm(UserCreationForm):
    full_name = forms.CharField(max_length=150, label='Full name')
    email = forms.EmailField(max_length=254)
    phone = forms.CharField(max_length=20, validators=(PHONE_VALIDATOR,))

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username', 'full_name', 'email', 'phone', 'password1', 'password2')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'input')

    def clean_username(self):
        username = self.cleaned_data['username'].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('That username is already in use.')
        return username

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account already uses that email address.')
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        name = self.cleaned_data['full_name'].strip().split(maxsplit=1)
        user.first_name = name[0]
        user.last_name = name[1] if len(name) > 1 else ''
        if commit:
            user.save()
        return user


class LoginForm(forms.Form):
    username = forms.CharField(max_length=254, label='Username or email')
    password = forms.CharField(widget=forms.PasswordInput, strip=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'input')


class CustomerProfileForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150, required=False, label='First name')
    last_name = forms.CharField(max_length=150, required=False, label='Last name')
    email = forms.EmailField(max_length=254)
    phone = forms.CharField(max_length=20, required=False, validators=(PHONE_VALIDATOR,))

    class Meta:
        model = CustomerProfile
        fields = ('first_name', 'last_name', 'email', 'phone', 'photo')

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        if user is not None and not self.is_bound:
            self.initial.update({
                'first_name': user.first_name,
                'last_name': user.last_name,
                'email': user.email,
            })
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'input')

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        users = User.objects.filter(email__iexact=email)
        if self.user is not None:
            users = users.exclude(pk=self.user.pk)
        if users.exists():
            raise forms.ValidationError('An account already uses that email address.')
        return email


class AddressForm(forms.ModelForm):
    phone = forms.CharField(max_length=20, validators=(PHONE_VALIDATOR,))

    class Meta:
        model = Address
        fields = (
            'label', 'recipient_name', 'phone', 'address_line', 'city', 'state', 'pincode', 'is_default',
        )
        widgets = {'address_line': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault('class', 'input')

    def clean_pincode(self):
        value = self.cleaned_data['pincode'].strip()
        if not value or len(value) > 20:
            raise forms.ValidationError('Enter a valid postal or PIN code.')
        return value


class ManagerAssignmentForm(forms.Form):
    user = forms.ModelChoiceField(queryset=User.objects.filter(is_superuser=False).order_by('username'))
    restaurant = forms.ModelChoiceField(queryset=Restaurant.objects.order_by('name'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'select')

    def clean(self):
        cleaned = super().clean()
        user = cleaned.get('user')
        restaurant = cleaned.get('restaurant')
        if not user or not restaurant:
            return cleaned
        user_assignment = RestaurantManagerProfile.objects.filter(user=user).first()
        if user_assignment and user_assignment.restaurant_id != restaurant.pk:
            self.add_error('user', 'This account already manages another restaurant.')
        restaurant_assignment = RestaurantManagerProfile.objects.filter(restaurant=restaurant).first()
        if restaurant_assignment and restaurant_assignment.user_id != user.pk:
            self.add_error('restaurant', 'This restaurant already has an assigned manager.')
        return cleaned


class RestaurantManagementForm(forms.ModelForm):
    class Meta:
        model = Restaurant
        fields = ('name', 'description', 'cuisine', 'address', 'city', 'phone', 'image',
                  'opening_time', 'closing_time', 'is_available')
        widgets = {'description': forms.Textarea(attrs={'rows': 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'input')

    def clean_image(self):
        return validate_image_upload(self.cleaned_data.get('image'))


def validate_image_upload(upload):
    if not upload or not getattr(upload, 'name', None):
        return upload
    if upload.size > 5 * 1024 * 1024:
        raise ValidationError('Images must be 5 MB or smaller.')
    try:
        upload.seek(0)
        image = Image.open(upload)
        image.verify()
        image_format = image.format
    except (UnidentifiedImageError, OSError, ValueError):
        raise ValidationError('Upload a valid JPEG, PNG, or WEBP image.')
    finally:
        upload.seek(0)
    if image_format not in {'JPEG', 'PNG', 'WEBP'}:
        raise ValidationError('Upload a valid JPEG, PNG, or WEBP image.')
    return upload


class MenuCategoryForm(forms.ModelForm):
    class Meta:
        model = MenuCategory
        fields = ('name', 'sort_order', 'is_active')

    def __init__(self, *args, restaurant, **kwargs):
        self.restaurant = restaurant
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'input')

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        matches = MenuCategory.objects.filter(restaurant=self.restaurant, name__iexact=name)
        if self.instance.pk:
            matches = matches.exclude(pk=self.instance.pk)
        if matches.exists():
            raise ValidationError('This restaurant already has a category with that name.')
        return name


class MenuItemManagementForm(forms.ModelForm):
    class Meta:
        model = MenuItem
        fields = ('name', 'description', 'price', 'category', 'dietary_type', 'image', 'is_available')
        widgets = {'description': forms.Textarea(attrs={'rows': 4}), 'price': forms.NumberInput(attrs={'step': '0.01', 'min': '0.01'})}

    def __init__(self, *args, restaurant, **kwargs):
        self.restaurant = restaurant
        super().__init__(*args, **kwargs)
        self.fields['category'].queryset = MenuCategory.objects.filter(restaurant=restaurant)
        self.fields['category'].required = False
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'input')

    def clean_price(self):
        price = self.cleaned_data['price']
        if price <= 0:
            raise ValidationError('Price must be greater than zero.')
        return price

    def clean_image(self):
        return validate_image_upload(self.cleaned_data.get('image'))


class ReviewForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ('rating', 'comment')
        widgets = {'comment': forms.Textarea(attrs={'rows': 4, 'maxlength': 2000})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['rating'].widget = forms.Select(choices=[('', 'Choose a rating')] + list(Review._meta.get_field('rating').choices or [(i, f'{i} / 5') for i in range(1, 6)]))
        self.fields['rating'].required = True
        self.fields['comment'].required = True
        for name, field in self.fields.items():
            field.widget.attrs.setdefault('class', 'select' if name == 'rating' else 'input')

    def clean_comment(self):
        comment = self.cleaned_data['comment'].strip()
        if not comment:
            raise forms.ValidationError('Write a short comment before submitting your review.')
        return comment

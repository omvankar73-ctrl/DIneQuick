# DineQuick

DineQuick is a Django restaurant discovery and ordering website. Customers can browse restaurants and menus, keep a persistent cart, check out with a saved delivery address, follow an order, and review a restaurant after delivery. Restaurant managers use role protected pages to maintain their restaurant and menu, process orders, and read customer reviews. Platform administrators can manage manager assignments and restaurant approval.

The project uses server rendered Django templates, Django forms, SQLite, and Bootstrap 5 styling. It has no REST API or separate frontend service.

## Main capabilities

- Restaurant search, cuisine and availability filters, ratings, sorting, and pagination
- Restaurant details with menu categories, item prices, dietary labels, availability, and image fallbacks
- Customer accounts, profiles, delivery addresses, and role based navigation
- Persistent single restaurant cart, checkout, order snapshots, and duplicate checkout protection
- Restaurant scoped manager tools for restaurant information, categories, menu items, orders, and reviews
- Validated order lifecycle, customer cancellation for eligible orders, status history, and in site notifications
- Customer reviews after delivery, with one review per customer and restaurant and owner only edit/delete
- Responsive layouts and CSRF protected state changing forms

## Requirements

- Python 3.12 or a Python version supported by the pinned Django release
- Dependencies listed in `requirements.txt`

## Local setup

From the repository root, create and activate a virtual environment, then install the small runtime dependency set:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

On macOS or Linux, use `python3 -m venv .venv` and `source .venv/bin/activate` instead.

Optional local settings can be copied from `.env.example` into your shell environment. Django reads the documented variables directly from the process environment; it does not load `.env` files automatically. A random development secret is generated when `DJANGO_SECRET_KEY` is omitted while debug mode is enabled. Production requires an explicit secret and `DJANGO_DEBUG=false`.

Apply migrations to the configured development database and start the server:

```powershell
python manage.py migrate
python manage.py runserver
```

The site is available at `http://127.0.0.1:8000/`. This project is configured to use `dinequick_dev.sqlite3` in the repository root. Keep local database files out of source control; the existing `db.sqlite3` file is legacy project data and is not the configured development database.

Uploaded images are stored under `media/`. The repository includes sample image assets used by the existing seed data. To load or refresh sample restaurant/menu records, review the `seed_restaurants` management command and run:

```powershell
python manage.py seed_restaurants
```

## Roles and navigation

- Customers browse, manage their account and addresses, order, track their own orders, and review restaurants after delivery.
- Restaurant managers only see data for their assigned restaurant and can update its orders, menu, categories, profile, and review list.
- Platform administrators can use the platform dashboard for manager assignment and account/restaurant controls.

Create a superuser with `python manage.py createsuperuser` when administrative access is needed. Manager and customer capabilities are checked on the server as well as reflected in navigation.

## Tests and maintenance

Run the Django checks and application tests from the repository root:

```powershell
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test myapp
```

Create a migration after a model change with `python manage.py makemigrations myapp`, then apply it with `python manage.py migrate`. Do not delete or recreate the existing migration history.

## Screenshots

Existing project screenshots are stored in [`myapp/static/screenshots`](myapp/static/screenshots/):

![DineQuick home page](myapp/static/screenshots/Home_page1.png)

![Restaurant browsing page](myapp/static/screenshots/Restaurant_page1.png)

![Cart page](myapp/static/screenshots/Cart.png)

## Project layout

```text
DineQick/                 Django settings, root URLs, and WSGI/ASGI entry points
myapp/                    Models, views, forms, permissions, templates, static assets, and tests
myapp/migrations/         Versioned database schema changes
media/                    Restaurant and menu image assets
manage.py                 Django management entry point
```

## Configuration reference

| Variable | Purpose | Local default |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | Django signing key; required with debug disabled | Generated at process startup in debug mode |
| `DJANGO_DEBUG` | Enable Django debug behavior | `true` |
| `DJANGO_ALLOWED_HOSTS` | Comma separated host names | `localhost,127.0.0.1,testserver` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma separated trusted HTTPS origins | Empty |
| `DJANGO_SECURE_SSL_REDIRECT` | Redirect HTTP requests to HTTPS | `false` |
| `DJANGO_SECURE_HSTS_SECONDS` | HSTS max age in seconds | `0` in debug mode |
| `DINEQUICK_DELIVERY_FEE` | Nonnegative checkout delivery fee | `0.00` |

## Possible next improvements

- Add payment provider integration and refund workflows
- Add manager reporting exports and richer date range summaries
- Add email or push delivery for in site notifications
- Add automated browser based accessibility and responsive layout checks
- Add deployment specific static/media storage and operational monitoring

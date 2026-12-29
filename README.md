# 🍽️ DineQuick | Food Ordering & Restaurant Management System

A full-stack food ordering and restaurant management platform built using Python and Django, designed to simplify food browsing, menu management, shopping cart operations and customer order processing.

## 📌 Project Overview

DineQuick is a Django-based food ordering application designed to connect customers with restaurant food services through a user-friendly platform.

The application is planned around two primary user roles: Customers and Restaurant Managers. Customers can browse food items, manage their shopping carts and place orders, while restaurant managers can manage food listings, update menu information and handle incoming orders.

## 🚀 Key Features

### 👤 User Authentication & Authorization
- User registration and login functionality.
- Role-based authentication for customers and restaurant managers.
- Separate dashboards based on user roles.
- Access control for role-specific functionalities.

### 🍔 Customer Dashboard
- Browse available food items.
- View food details and pricing information.
- Search and filter food items by name and category.
- Add and remove items from the shopping cart.
- Update food item quantities.
- Place customer orders.
- View order history and order status.

### 🏪 Restaurant Manager Dashboard
- Add new food items to the menu.
- Update existing food information.
- Delete food listings.
- Manage food categories and pricing.
- Update food availability.
- View and manage incoming customer orders.

### 🛒 Shopping Cart & Order Management
- Add and remove food items from the cart.
- Manage cart quantities.
- Calculate order totals.
- Place customer orders.
- Maintain customer order information.
- Track order status (Pending, Confirmed, Preparing, Delivered).

## 🛠️ Technology Stack

| Technology | Purpose |
|---|---|
| Python | Backend programming |
| Django | Full-stack web framework |
| Django REST Framework | REST API development |
| Django ORM | Database operations |
| SQLite | Database management |
| HTML5 | Web page structure |
| CSS3 | Styling |
| Bootstrap 5 | Responsive UI |
| JavaScript | Frontend interactions |
| Postman | API testing |
| Git & GitHub | Version control |

## 🏗️ Application Architecture

DineQuick is designed around two primary user roles.

### 1. Customer Workflow

```text
Customer Registration / Login
          ↓
    Customer Dashboard
          ↓
      Browse Menu
          ↓
  Search & Filter Food Items
          ↓
      Shopping Cart
          ↓
       Place Order
          ↓
     Order Management
          ↓
     Track Order Status
```

### 2. Restaurant Manager Workflow

```text
Restaurant Manager Login
          ↓
  Manager Dashboard
          ↓
    Manage Food Menu
          ↓
 Add / Update / Delete Items
          ↓
  Manage Food Availability
          ↓
   View Customer Orders
          ↓
   Update Order Status
```

## 🗄️ Database Design

The application uses Django ORM for database operations and relational data management.

| Model | Responsibility |
|---|---|
| User | User authentication and account details |
| Restaurant | Restaurant information |
| Category | Food categories |
| FoodItem | Food details, pricing and availability |
| Cart | Customer shopping cart |
| CartItem | Individual cart items and quantities |
| Order | Customer order information |
| OrderItem | Food items associated with orders |


## 🔐 Security & Access Control

- Role-based access for customers and restaurant managers.
- Django authentication for user account management.
- Protected role-specific application functionality.
- Server-side validation of application data.

## 🔮 Future Enhancements

- Online payment gateway integration.
- Food ratings and customer reviews.
- Order notifications.
- Advanced restaurant analytics.
- Improved API security and automated testing.
- Real-time order status updates.

## 🎯 Learning Outcomes

- Developed practical full-stack application development skills using Django.
- Implemented user authentication and role-based authorization.
- Worked with Django ORM and relational database relationships.
- Built food menu, shopping cart and order management workflows.
- Gained experience in REST API development and testing.

## 👨‍💻 Author

**Om Vankar**

Python Backend Developer

- GitHub: [omvankar73-ctrl](https://github.com/omvankar73-ctrl)

---

*DineQuick demonstrates practical full-stack development concepts through a food ordering and restaurant management application.*

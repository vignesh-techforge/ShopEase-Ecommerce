"""
ShopEase - E-Commerce Web Application
Flask + SQLite (internship project)

Run the app:               python app.py
Create the first admin:    python app.py create-admin
"""

import getpass
import hmac
import math
import os
import re
import secrets
import sqlite3
import sys
from contextlib import contextmanager
from functools import wraps

from flask import (Flask, abort, flash, g, redirect, render_template,
                   render_template_string, request, session, url_for)
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
ORDER_STATUSES = ["Pending", "Processing", "Shipped", "Delivered", "Cancelled"]
PAYMENT_METHOD = "Cash on Delivery (simulated)"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_QTY = 99

app = Flask(__name__)


def load_or_create_secret_key():
    """Use SECRET_KEY from the environment, otherwise generate one and keep it
    in secret.key (so sessions survive restarts). Nothing is hardcoded."""
    key = os.environ.get("SECRET_KEY")
    if key:
        return key
    path = os.path.join(BASE_DIR, "secret.key")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            key = f.read().strip()
        if key:
            return key
    key = secrets.token_hex(32)
    with open(path, "w", encoding="utf-8") as f:
        f.write(key)
    return key


app.config.update(
    DATABASE=os.path.join(BASE_DIR, "database.db"),
    SEED_SAMPLE_DATA=True,
    SECRET_KEY=load_or_create_secret_key(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE") == "1",
)

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS products (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    price       REAL NOT NULL CHECK (price >= 0),
    stock       INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    category    TEXT NOT NULL DEFAULT 'General',
    image_url   TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cart_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    UNIQUE (user_id, product_id)
);

CREATE TABLE IF NOT EXISTS orders (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL REFERENCES users(id),
    customer_name  TEXT NOT NULL,
    address        TEXT NOT NULL,
    payment_method TEXT NOT NULL DEFAULT 'Cash on Delivery (simulated)',
    total          REAL NOT NULL CHECK (total >= 0),
    status         TEXT NOT NULL DEFAULT 'Pending'
                   CHECK (status IN ('Pending','Processing','Shipped','Delivered','Cancelled')),
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS order_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id     INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id   INTEGER REFERENCES products(id) ON DELETE SET NULL,
    product_name TEXT NOT NULL,
    price        REAL NOT NULL CHECK (price >= 0),
    quantity     INTEGER NOT NULL CHECK (quantity > 0)
);

CREATE INDEX IF NOT EXISTS idx_cart_user ON cart_items(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_items_order ON order_items(order_id);
"""

SAMPLE_PRODUCTS = [
    ("Wireless Headphones", "Over-ear Bluetooth headphones with deep bass and 30 hours of battery life.", 2499.00, 25, "Electronics"),
    ("Smart Fitness Band", "Tracks steps, heart rate and sleep. Water resistant with a bright display.", 1799.00, 40, "Electronics"),
    ("Laptop Backpack", "Water-resistant 25L backpack with padded laptop compartment and USB charging port.", 1299.00, 30, "Accessories"),
    ("Stainless Steel Bottle", "Insulated 750 ml bottle that keeps drinks cold for 24 hours or hot for 12.", 599.00, 60, "Home"),
    ("Cotton T-Shirt", "Soft, breathable 100% cotton round-neck t-shirt in a regular fit.", 499.00, 80, "Clothing"),
    ("Running Shoes", "Lightweight cushioned running shoes with a durable non-slip sole.", 2999.00, 15, "Clothing"),
    ("Desk Lamp", "Adjustable LED desk lamp with three brightness levels and a flexible neck.", 899.00, 20, "Home"),
    ("Mechanical Keyboard", "Compact mechanical keyboard with tactile switches and white backlight.", 3499.00, 0, "Electronics"),
]


def get_db():
    """One SQLite connection per request, with foreign keys enforced."""
    if "db" not in g:
        conn = sqlite3.connect(app.config["DATABASE"], isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def transaction(db):
    """BEGIN ... COMMIT, or ROLLBACK if anything fails."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def init_db():
    """Create tables (and sample products on a brand-new store)."""
    db = get_db()
    db.executescript(SCHEMA)
    if app.config.get("SEED_SAMPLE_DATA"):
        count = db.execute("SELECT COUNT(*) AS n FROM products").fetchone()["n"]
        if count == 0:
            db.executemany(
                "INSERT INTO products (name, description, price, stock, category) "
                "VALUES (?, ?, ?, ?, ?)", SAMPLE_PRODUCTS)
    app.config["DB_READY_FOR"] = app.config["DATABASE"]


# ---------------------------------------------------------------------------
# Request hooks, helpers, error pages
# ---------------------------------------------------------------------------

@app.before_request
def ensure_db():
    if request.endpoint == "static":
        return
    if app.config.get("DB_READY_FOR") != app.config["DATABASE"]:
        init_db()


@app.before_request
def load_user():
    g.user = None
    if request.endpoint == "static":
        return
    user_id = session.get("user_id")
    if user_id is not None:
        g.user = get_db().execute(
            "SELECT id, name, email, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if g.user is None:
            session.clear()


def get_csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return session["csrf_token"]


@app.before_request
def csrf_protect():
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRFToken") or ""
        expected = session.get("csrf_token", "")
        if not expected or not hmac.compare_digest(sent, expected):
            abort(400, description="Your form session expired or is invalid. Please go back, refresh the page and try again.")


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.context_processor
def inject_globals():
    user = getattr(g, "user", None)
    cart_count = 0
    if user is not None:
        row = get_db().execute(
            "SELECT COALESCE(SUM(quantity), 0) AS n FROM cart_items WHERE user_id = ?",
            (user["id"],)).fetchone()
        cart_count = row["n"]
    return {
        "csrf_token": get_csrf_token,
        "current_user": user,
        "cart_count": cart_count,
        "ORDER_STATUSES": ORDER_STATUSES,
    }


@app.template_filter("money")
def money(value):
    return "\u20b9{:,.2f}".format(float(value or 0))


ERROR_PAGE = """{% extends "base.html" %}
{% block title %}Error {{ code }}{% endblock %}
{% block content %}
<section class="card narrow center">
  <h1>{{ code }}</h1>
  <p>{{ message }}</p>
  <a class="btn btn-primary" href="{{ url_for('index') }}">Back to home</a>
</section>
{% endblock %}"""

ERROR_MESSAGES = {
    403: "You do not have permission to access this page.",
    404: "Sorry, we could not find that page.",
    405: "That action is not allowed here.",
}


@app.errorhandler(HTTPException)
def handle_http_error(err):
    message = ERROR_MESSAGES.get(err.code) or err.description
    return render_template_string(ERROR_PAGE, code=err.code, message=message), err.code


def parse_int(value):
    """Return an int, or None if the value is not a whole number."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def safe_next(target, fallback_endpoint):
    """Only allow redirects to paths inside this site."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for(fallback_endpoint)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please log in to continue.", "error")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please log in to continue.", "error")
            return redirect(url_for("login"))
        if g.user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def validate_user_fields(name, email, password):
    errors = []
    if not name or len(name) > 100:
        errors.append("Name is required (maximum 100 characters).")
    if not email or len(email) > 254 or not EMAIL_RE.match(email):
        errors.append("Please enter a valid email address.")
    if len(password) < 8:
        errors.append("Password must be at least 8 characters long.")
    elif len(password) > 128:
        errors.append("Password must be at most 128 characters long.")
    return errors


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        errors = validate_user_fields(name, email, password)
        if password != confirm:
            errors.append("Passwords do not match.")
        db = get_db()
        if not errors and db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            errors.append("An account with this email already exists.")
        if not errors:
            try:
                # The role is always 'user' - it is never read from the form.
                db.execute(
                    "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'user')",
                    (name, email, generate_password_hash(password)))
            except sqlite3.IntegrityError:
                errors.append("An account with this email already exists.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("register.html", name=name, email=email), 400
        flash("Registration successful! Please log in.", "success")
        return redirect(url_for("login"))
    return render_template("register.html", name="", email="")


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user is None or not check_password_hash(user["password_hash"], password):
            flash("Invalid email or password.", "error")
            return render_template("login.html", email=email), 401
        session.clear()  # drop old session data and get a fresh CSRF token
        session["user_id"] = user["id"]
        flash("Welcome back, {}!".format(user["name"]), "success")
        if user["role"] == "admin":
            return redirect(url_for("admin_dashboard"))
        return redirect(url_for("index"))
    return render_template("login.html", email="")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Product catalog
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    q = request.args.get("q", "").strip()[:100]
    category = request.args.get("category", "").strip()[:50]
    sql = "SELECT * FROM products WHERE 1 = 1"
    params = []
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        sql += " AND (name LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\')"
        params += [like, like]
    if category:
        sql += " AND category = ?"
        params.append(category)
    sql += " ORDER BY (stock > 0) DESC, id DESC"
    db = get_db()
    products = db.execute(sql, params).fetchall()
    categories = [r["category"] for r in db.execute(
        "SELECT DISTINCT category FROM products ORDER BY category")]
    return render_template("index.html", products=products, categories=categories,
                           q=q, selected_category=category, product=None)


@app.route("/product/<int:product_id>")
def product_detail(product_id):
    product = get_db().execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if product is None:
        abort(404)
    return render_template("index.html", product=product, products=[], categories=[],
                           q="", selected_category="")


# ---------------------------------------------------------------------------
# Shopping cart
# ---------------------------------------------------------------------------

def get_cart(db, user_id):
    rows = db.execute(
        "SELECT c.id AS item_id, c.quantity, p.id AS product_id, p.name, p.price, "
        "p.stock, p.image_url, p.category "
        "FROM cart_items c JOIN products p ON p.id = c.product_id "
        "WHERE c.user_id = ? ORDER BY c.id", (user_id,)).fetchall()
    items, total = [], 0.0
    for row in rows:
        item = dict(row)
        item["line_total"] = round(item["price"] * item["quantity"], 2)
        total += item["line_total"]
        items.append(item)
    return items, round(total, 2)


@app.route("/cart")
@login_required
def cart():
    items, total = get_cart(get_db(), g.user["id"])
    return render_template("cart.html", items=items, total=total)


@app.route("/cart/add/<int:product_id>", methods=["POST"])
@login_required
def cart_add(product_id):
    db = get_db()
    back = safe_next(request.form.get("return_to"), "index")
    product = db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if product is None:
        abort(404)
    quantity = parse_int(request.form.get("quantity", "1"))
    if quantity is None or quantity < 1 or quantity > MAX_QTY:
        flash("Please enter a valid quantity (1 to {}).".format(MAX_QTY), "error")
        return redirect(back)
    if product["stock"] < 1:
        flash("Sorry, {} is out of stock.".format(product["name"]), "error")
        return redirect(back)
    existing = db.execute(
        "SELECT quantity FROM cart_items WHERE user_id = ? AND product_id = ?",
        (g.user["id"], product_id)).fetchone()
    new_total = quantity + (existing["quantity"] if existing else 0)
    if new_total > product["stock"]:
        flash("Only {} unit(s) of {} available.".format(product["stock"], product["name"]), "error")
        return redirect(back)
    if new_total > MAX_QTY:
        flash("You can order at most {} units of one product.".format(MAX_QTY), "error")
        return redirect(back)
    db.execute(
        "INSERT INTO cart_items (user_id, product_id, quantity) VALUES (?, ?, ?) "
        "ON CONFLICT(user_id, product_id) DO UPDATE SET quantity = ?",
        (g.user["id"], product_id, new_total, new_total))
    flash("{} added to your cart.".format(product["name"]), "success")
    return redirect(back)


def get_own_cart_item(db, item_id):
    item = db.execute(
        "SELECT c.id, c.quantity, p.name, p.stock FROM cart_items c "
        "JOIN products p ON p.id = c.product_id WHERE c.id = ? AND c.user_id = ?",
        (item_id, g.user["id"])).fetchone()
    if item is None:
        abort(404)
    return item


@app.route("/cart/update/<int:item_id>", methods=["POST"])
@login_required
def cart_update(item_id):
    db = get_db()
    item = get_own_cart_item(db, item_id)
    action = request.form.get("action", "set")
    if action == "inc":
        new_qty = item["quantity"] + 1
    elif action == "dec":
        new_qty = item["quantity"] - 1
    elif action == "set":
        new_qty = parse_int(request.form.get("quantity"))
    else:
        abort(400)
    if new_qty is None or new_qty < 0 or (action == "set" and new_qty < 1):
        flash("Please enter a valid quantity.", "error")
    elif new_qty == 0:
        db.execute("DELETE FROM cart_items WHERE id = ? AND user_id = ?", (item_id, g.user["id"]))
        flash("{} removed from your cart.".format(item["name"]), "success")
    elif new_qty > item["stock"]:
        flash("Only {} unit(s) of {} available.".format(item["stock"], item["name"]), "error")
    elif new_qty > MAX_QTY:
        flash("You can order at most {} units of one product.".format(MAX_QTY), "error")
    else:
        db.execute("UPDATE cart_items SET quantity = ? WHERE id = ? AND user_id = ?",
                   (new_qty, item_id, g.user["id"]))
        flash("Cart updated.", "success")
    return redirect(url_for("cart"))


@app.route("/cart/remove/<int:item_id>", methods=["POST"])
@login_required
def cart_remove(item_id):
    db = get_db()
    item = get_own_cart_item(db, item_id)
    db.execute("DELETE FROM cart_items WHERE id = ? AND user_id = ?", (item_id, g.user["id"]))
    flash("{} removed from your cart.".format(item["name"]), "success")
    return redirect(url_for("cart"))


# ---------------------------------------------------------------------------
# Checkout and orders
# ---------------------------------------------------------------------------

class CheckoutError(Exception):
    pass


@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    db = get_db()
    items, total = get_cart(db, g.user["id"])
    if not items:
        flash("Your cart is empty.", "error")
        return redirect(url_for("cart"))

    if request.method == "GET":
        # One-time token: stops the same checkout form being submitted twice.
        session["checkout_token"] = secrets.token_hex(16)
        return render_template("checkout.html", items=items, total=total,
                               checkout_token=session["checkout_token"],
                               customer_name=g.user["name"], address="",
                               payment_method=PAYMENT_METHOD)

    sent = request.form.get("checkout_token", "")
    expected = session.get("checkout_token", "")
    if not expected or not hmac.compare_digest(sent, expected):
        flash("This checkout form has expired or was already submitted. Please review your cart.", "error")
        return redirect(url_for("cart"))

    customer_name = request.form.get("customer_name", "").strip()
    address = request.form.get("address", "").strip()
    errors = []
    if len(customer_name) < 2 or len(customer_name) > 100:
        errors.append("Please enter your full name (2 to 100 characters).")
    if len(address) < 10 or len(address) > 500:
        errors.append("Please enter a complete delivery address (10 to 500 characters).")
    if errors:
        for e in errors:
            flash(e, "error")
        return render_template("checkout.html", items=items, total=total,
                               checkout_token=expected, customer_name=customer_name,
                               address=address, payment_method=PAYMENT_METHOD), 400

    session.pop("checkout_token", None)  # token is now used up
    try:
        with transaction(db):
            # Prices, totals and stock are always re-read from the database here.
            rows = db.execute(
                "SELECT c.quantity, p.id, p.name, p.price, p.stock "
                "FROM cart_items c JOIN products p ON p.id = c.product_id "
                "WHERE c.user_id = ?", (g.user["id"],)).fetchall()
            if not rows:
                raise CheckoutError("Your cart is empty.")
            order_total = 0.0
            for row in rows:
                if row["quantity"] > row["stock"]:
                    raise CheckoutError("Not enough stock for {} (only {} left). Please update your cart.".format(
                        row["name"], row["stock"]))
                order_total += row["price"] * row["quantity"]
            order_total = round(order_total, 2)
            cur = db.execute(
                "INSERT INTO orders (user_id, customer_name, address, payment_method, total, status) "
                "VALUES (?, ?, ?, ?, ?, 'Pending')",
                (g.user["id"], customer_name, address, PAYMENT_METHOD, order_total))
            order_id = cur.lastrowid
            for row in rows:
                db.execute(
                    "INSERT INTO order_items (order_id, product_id, product_name, price, quantity) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (order_id, row["id"], row["name"], row["price"], row["quantity"]))
                updated = db.execute(
                    "UPDATE products SET stock = stock - ? WHERE id = ? AND stock >= ?",
                    (row["quantity"], row["id"], row["quantity"]))
                if updated.rowcount != 1:
                    raise CheckoutError("{} just went out of stock. Please update your cart.".format(row["name"]))
            db.execute("DELETE FROM cart_items WHERE user_id = ?", (g.user["id"],))
    except CheckoutError as err:
        flash(str(err), "error")
        return redirect(url_for("cart"))

    flash("Order #{} placed successfully! Payment: Cash on Delivery.".format(order_id), "success")
    return redirect(url_for("order_detail", order_id=order_id))


@app.route("/orders")
@login_required
def orders():
    rows = get_db().execute(
        "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC", (g.user["id"],)).fetchall()
    return render_template("orders.html", orders=rows, order=None, items=[])


@app.route("/orders/<int:order_id>")
@login_required
def order_detail(order_id):
    db = get_db()
    # The user_id condition guarantees users only see their own orders.
    order = db.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?",
                       (order_id, g.user["id"])).fetchone()
    if order is None:
        abort(404)
    items = db.execute("SELECT * FROM order_items WHERE order_id = ? ORDER BY id",
                       (order_id,)).fetchall()
    return render_template("orders.html", orders=[], order=order, items=items)


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------

PRODUCT_FIELDS = ("name", "description", "price", "stock", "category", "image_url")


def parse_product_form(form):
    errors = []
    name = form.get("name", "").strip()
    description = form.get("description", "").strip()
    category = form.get("category", "").strip() or "General"
    image_url = form.get("image_url", "").strip()
    if not name or len(name) > 120:
        errors.append("Product name is required (maximum 120 characters).")
    if len(description) > 1000:
        errors.append("Description must be at most 1000 characters.")
    if len(category) > 50:
        errors.append("Category must be at most 50 characters.")
    if image_url and (len(image_url) > 500 or not re.match(r"^https?://", image_url, re.I)):
        errors.append("Image URL must start with http:// or https:// (or leave it empty).")
    try:
        price = round(float(form.get("price", "").strip()), 2)
        if not math.isfinite(price) or price < 0 or price > 10000000:
            raise ValueError
    except ValueError:
        price = None
        errors.append("Price must be a number between 0 and 10,000,000.")
    stock = parse_int(form.get("stock", ""))
    if stock is None or stock < 0 or stock > 1000000:
        stock = None
        errors.append("Stock must be a whole number between 0 and 1,000,000.")
    data = {"name": name, "description": description, "price": price, "stock": stock,
            "category": category, "image_url": image_url}
    return data, errors


def render_admin(form=None, editing_id=None, status=200):
    db = get_db()
    products = db.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
    orders_ = db.execute(
        "SELECT o.*, u.name AS user_name, u.email AS user_email FROM orders o "
        "JOIN users u ON u.id = o.user_id ORDER BY o.id DESC").fetchall()
    items_by_order = {}
    for it in db.execute("SELECT * FROM order_items ORDER BY id"):
        items_by_order.setdefault(it["order_id"], []).append(it)
    stats = {
        "products": len(products),
        "orders": len(orders_),
        "pending": sum(1 for o in orders_ if o["status"] == "Pending"),
        "users": db.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'user'").fetchone()["n"],
    }
    blank = {k: "" for k in PRODUCT_FIELDS}
    return render_template("admin.html", products=products, orders=orders_,
                           items_by_order=items_by_order, stats=stats,
                           form=form or blank, editing_id=editing_id), status


@app.route("/admin")
@admin_required
def admin_dashboard():
    return render_admin()


@app.route("/admin/products/add", methods=["POST"])
@admin_required
def admin_add_product():
    data, errors = parse_product_form(request.form)
    if errors:
        for e in errors:
            flash(e, "error")
        return render_admin(form={k: request.form.get(k, "") for k in PRODUCT_FIELDS}, status=400)
    get_db().execute(
        "INSERT INTO products (name, description, price, stock, category, image_url) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (data["name"], data["description"], data["price"], data["stock"],
         data["category"], data["image_url"]))
    flash("Product added.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/products/<int:product_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_product(product_id):
    db = get_db()
    product = db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if product is None:
        abort(404)
    if request.method == "GET":
        return render_admin(form={k: product[k] for k in PRODUCT_FIELDS}, editing_id=product_id)
    data, errors = parse_product_form(request.form)
    if errors:
        for e in errors:
            flash(e, "error")
        return render_admin(form={k: request.form.get(k, "") for k in PRODUCT_FIELDS},
                            editing_id=product_id, status=400)
    db.execute(
        "UPDATE products SET name = ?, description = ?, price = ?, stock = ?, "
        "category = ?, image_url = ? WHERE id = ?",
        (data["name"], data["description"], data["price"], data["stock"],
         data["category"], data["image_url"], product_id))
    flash("Product updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/products/<int:product_id>/delete", methods=["POST"])
@admin_required
def admin_delete_product(product_id):
    db = get_db()
    product = db.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()
    if product is None:
        abort(404)
    # Cart rows are removed automatically; past orders keep the product name and price.
    db.execute("DELETE FROM products WHERE id = ?", (product_id,))
    flash("Product '{}' deleted.".format(product["name"]), "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/orders/<int:order_id>/status", methods=["POST"])
@admin_required
def admin_update_order_status(order_id):
    db = get_db()
    new_status = request.form.get("status", "")
    if new_status not in ORDER_STATUSES:
        flash("Invalid order status.", "error")
        return redirect(url_for("admin_dashboard"))
    with transaction(db):
        order = db.execute("SELECT id, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            abort(404)  # the transaction helper rolls back automatically
        if order["status"] == "Cancelled":
            flash("Order #{} is cancelled and can no longer be changed.".format(order_id), "error")
            return redirect(url_for("admin_dashboard"))
        if new_status == "Cancelled":
            # Put the stock of a cancelled order back on the shelf.
            for it in db.execute("SELECT product_id, quantity FROM order_items WHERE order_id = ?",
                                 (order_id,)).fetchall():
                if it["product_id"] is not None:
                    db.execute("UPDATE products SET stock = stock + ? WHERE id = ?",
                               (it["quantity"], it["product_id"]))
        db.execute("UPDATE orders SET status = ? WHERE id = ?", (new_status, order_id))
    flash("Order #{} status updated to {}.".format(order_id, new_status), "success")
    return redirect(url_for("admin_dashboard"))


# ---------------------------------------------------------------------------
# Command line: run the app / create the first admin
# ---------------------------------------------------------------------------

def create_admin_account(name, email, password):
    """Create an admin account, or promote an existing account to admin."""
    name, email = name.strip(), email.strip().lower()
    errors = validate_user_fields(name, email, password)
    if errors:
        raise ValueError(" ".join(errors))
    with app.app_context():
        init_db()
        db = get_db()
        existing = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            db.execute("UPDATE users SET role = 'admin', name = ?, password_hash = ? WHERE id = ?",
                       (name, generate_password_hash(password), existing["id"]))
            return "Existing account {} is now an admin.".format(email)
        db.execute("INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'admin')",
                   (name, email, generate_password_hash(password)))
        return "Admin account created for {}.".format(email)


def run_create_admin():
    name = os.environ.get("ADMIN_NAME", "")
    email = os.environ.get("ADMIN_EMAIL", "")
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not (email and password):
        print("Create the first ShopEase admin account")
        name = input("Admin name: ")
        email = input("Admin email: ")
        password = getpass.getpass("Password (min 8 characters, hidden): ")
        if password != getpass.getpass("Confirm password: "):
            print("Passwords do not match. Nothing was created.")
            sys.exit(1)
    try:
        print(create_admin_account(name or "Admin", email, password))
    except ValueError as err:
        print("Could not create admin:", err)
        sys.exit(1)


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    if command == "create-admin":
        run_create_admin()
    elif command == "run":
        with app.app_context():
            init_db()
        app.run(host=os.environ.get("HOST", "127.0.0.1"),
                port=int(os.environ.get("PORT", "5000")),
                debug=os.environ.get("FLASK_DEBUG") == "1")
    else:
        print("Usage: python app.py [run | create-admin]")
        sys.exit(1)


if __name__ == "__main__":
    main()

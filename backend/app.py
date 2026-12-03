"""Voltix store API – Flask + MySQL.

Run locally:
    pip install -r requirements.txt
    flask --app app init-db      # create tables and load the 20 products
    flask --app app run --debug  # http://127.0.0.1:5000/api/health
"""
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from functools import wraps
from pathlib import Path

import click
import jwt
from flask import Flask, g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

import db

HERE = Path(__file__).parent

# Same business rules as the React store (src/lib/utils.js, Checkout.jsx)
FREE_SHIPPING_FROM = Decimal("99")
SHIPPING_FEE = Decimal("9")
TAX_RATE = Decimal("0.05")
DELIVERY = {
    "standard": {"id": "standard", "name": "Standard delivery", "time": "3–5 business days", "price": Decimal("0")},
    "express": {"id": "express", "name": "Express delivery", "time": "1–2 business days", "price": Decimal("15")},
    "sameday": {"id": "sameday", "name": "Same-day delivery", "time": "Order before 2 pm", "price": Decimal("25")},
}
ORDER_STATUSES = ["Processing", "Packed", "Shipped", "Delivered", "Cancelled"]
EMAIL_RE = re.compile(r"^\S+@\S+\.\S+$")
MAX_QTY = 10


def money(x):
    return Decimal(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def num(x):
    """Decimal -> JSON number (149 stays 149, 31.45 stays 31.45)."""
    if x is None:
        return None
    d = Decimal(str(x))
    return int(d) if d == d.to_integral_value() else float(d)


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY", "dev-only-change-me"),
        TOKEN_DAYS=int(os.getenv("TOKEN_DAYS", "7")),
        ALLOWED_ORIGINS=[o.strip() for o in os.getenv(
            "ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173,https://aanchaldadwani.github.io").split(",") if o.strip()],
    )
    if config:
        app.config.update(config)
    db.init_app(app)
    if app.config["DATABASE_URL"].startswith("mysql") and app.config["SECRET_KEY"] == "dev-only-change-me":
        raise RuntimeError("Set the SECRET_KEY environment variable before using MySQL / going live.")
    register_routes(app)
    register_cli(app)
    return app


# ---------- helpers ----------

def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("Send a JSON body")
    return data


def text(data, key, min_len=1, max_len=255, label=None):
    v = str(data.get(key) or "").strip()
    if len(v) < min_len:
        raise ApiError(f"{label or key.capitalize()} is required" if min_len == 1 else f"{label or key.capitalize()} is too short")
    return v[:max_len]


def email_of(data, key="email"):
    v = str(data.get(key) or "").strip().lower()
    if not EMAIL_RE.match(v) or len(v) > 190:
        raise ApiError("Enter a valid email")
    return v


def make_token(user):
    exp = datetime.now(timezone.utc) + timedelta(days=g.app_config["TOKEN_DAYS"])
    return jwt.encode({"sub": str(user["id"]), "exp": exp}, g.app_config["SECRET_KEY"], algorithm="HS256")


def current_user(required=True):
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        if required:
            raise ApiError("Please log in", 401)
        return None
    try:
        payload = jwt.decode(header[7:], g.app_config["SECRET_KEY"], algorithms=["HS256"])
    except jwt.PyJWTError:
        raise ApiError("Your session has expired, please log in again", 401)
    user = db.query("SELECT id, name, email, phone, is_admin FROM users WHERE id = ?", (int(payload["sub"]),), one=True)
    if not user:
        raise ApiError("Account not found", 401)
    return user


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        g.user = current_user()
        return fn(*a, **kw)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        g.user = current_user()
        if not g.user["is_admin"]:
            raise ApiError("Admins only", 403)
        return fn(*a, **kw)
    return wrapper


def public_user(u):
    return {"id": u["id"], "name": u["name"], "email": u["email"], "phone": u.get("phone"), "isAdmin": bool(u.get("is_admin"))}


def product_json(r):
    return {
        "id": r["id"], "slug": r["slug"], "name": r["name"], "brand": r["brand"], "category": r["category_id"],
        "price": num(r["price"]), "oldPrice": num(r["old_price"]), "rating": num(r["rating"]), "reviews": r["reviews"],
        "stock": r["stock"], "badge": r["badge"], "isNew": bool(r["is_new"]), "short": r["short_description"],
        "photos": json.loads(r["photos"]), "colors": json.loads(r["colors"]),
        "features": json.loads(r["features"]), "specs": json.loads(r["specs"]),
    }


def order_json(o, items):
    d = DELIVERY.get(o["delivery_id"], DELIVERY["standard"])
    created = o["created_at"]
    if isinstance(created, str):
        created = datetime.fromisoformat(created)
    return {
        "id": o["id"],
        "date": created.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"),
        "status": o["status"],
        "customer": {"name": o["customer_name"], "email": o["email"], "phone": o["phone"]},
        "address": o["address"],
        "delivery": {**d, "price": num(o["delivery_fee"])},
        "payment": o["payment_method"],
        "coupon": o["coupon_code"],
        "items": [{"id": i["product_id"], "name": i["name"], "price": num(i["price"]), "qty": i["qty"], "color": i["color"], "photo": i["photo"]} for i in items],
        "totals": {"subtotal": num(o["subtotal"]), "discount": num(o["discount"]), "shipping": num(o["shipping"]),
                   "tax": num(o["tax"]), "total": num(o["total"]), "count": sum(i["qty"] for i in items)},
        "grandTotal": num(o["grand_total"]),
    }


def load_order(order_id):
    o = db.query("SELECT * FROM orders WHERE id = ?", (order_id,), one=True)
    if not o:
        return None
    items = db.query("SELECT * FROM order_items WHERE order_id = ? ORDER BY id", (order_id,))
    return order_json(o, items)


def find_coupon(code):
    if not code:
        return None
    c = db.query("SELECT code, rate FROM coupons WHERE code = ? AND active = 1", (code.strip().upper(),), one=True)
    if not c:
        raise ApiError("That coupon code is not valid")
    return c


def calc_totals(lines, coupon):
    subtotal = money(sum(Decimal(str(l["price"])) * l["qty"] for l in lines))
    discount = money(subtotal * Decimal(str(coupon["rate"]))) if coupon else Decimal("0.00")
    shipping = Decimal("0") if subtotal == 0 or subtotal - discount >= FREE_SHIPPING_FROM else SHIPPING_FEE
    tax = money((subtotal - discount) * TAX_RATE)
    total = money(subtotal - discount + shipping + tax)
    return {"subtotal": subtotal, "discount": discount, "shipping": shipping, "tax": tax, "total": total}


# ---------- routes ----------

def register_routes(app):
    @app.before_request
    def _setup():
        g.app_config = app.config
        if request.method == "OPTIONS":  # CORS preflight from the browser
            return "", 204

    @app.errorhandler(ApiError)
    def _api_error(e):
        return jsonify(error=e.message), e.status

    @app.errorhandler(404)
    def _not_found(_e):
        return jsonify(error="Not found"), 404

    @app.errorhandler(405)
    def _bad_method(_e):
        return jsonify(error="Method not allowed"), 405

    @app.errorhandler(500)
    def _server_error(_e):
        return jsonify(error="Something went wrong on our side"), 500

    # CORS: let the React store (another domain) call this API.
    @app.after_request
    def _cors(resp):
        origin = request.headers.get("Origin")
        allowed = app.config["ALLOWED_ORIGINS"]
        if origin and ("*" in allowed or origin in allowed):
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
            resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    @app.get("/api/health")
    def health():
        db.query("SELECT 1 AS ok", one=True)
        return {"status": "ok", "database": "mysql" if db.is_mysql() else "sqlite"}

    # --- catalogue ---
    @app.get("/api/categories")
    def categories():
        rows = db.query(
            "SELECT c.id, c.name, COUNT(p.id) AS count FROM categories c LEFT JOIN products p ON p.category_id = c.id "
            "GROUP BY c.id, c.name, c.sort_order ORDER BY c.sort_order")
        return {"categories": rows}

    @app.get("/api/brands")
    def brands():
        rows = db.query("SELECT brand, COUNT(*) AS count FROM products GROUP BY brand ORDER BY brand")
        return {"brands": [{"name": r["brand"], "count": r["count"]} for r in rows]}

    @app.get("/api/products")
    def products():
        a = request.args
        where, params = [], []
        if a.get("category"):
            cats = [c for c in a["category"].split(",") if c]
            where.append(f"category_id IN ({','.join('?' * len(cats))})"); params += cats
        if a.get("brand"):
            brands_ = [b for b in a["brand"].split(",") if b]
            where.append(f"brand IN ({','.join('?' * len(brands_))})"); params += brands_
        if a.get("q"):
            where.append("(LOWER(name) LIKE ? OR LOWER(brand) LIKE ? OR LOWER(short_description) LIKE ?)")
            like = f"%{a['q'].lower()}%"; params += [like, like, like]
        for key, op in (("min_price", ">="), ("max_price", "<=")):
            if a.get(key):
                try:
                    params.append(Decimal(a[key])); where.append(f"price {op} ?")
                except Exception:
                    raise ApiError(f"{key} must be a number")
        if a.get("in_stock") == "1":
            where.append("stock > 0")
        order = {"price_asc": "price ASC", "price_desc": "price DESC", "rating": "rating DESC, reviews DESC",
                 "newest": "is_new DESC, id DESC"}.get(a.get("sort"), "id ASC")
        sql = "SELECT * FROM products" + (" WHERE " + " AND ".join(where) if where else "") + f" ORDER BY {order}"
        rows = db.query(sql, tuple(params))
        return {"products": [product_json(r) for r in rows], "count": len(rows)}

    @app.get("/api/products/<slug>")
    def product(slug):
        r = db.query("SELECT * FROM products WHERE slug = ?", (slug,), one=True)
        if not r:
            raise ApiError("Product not found", 404)
        return {"product": product_json(r)}

    # --- auth ---
    @app.post("/api/auth/register")
    def register():
        d = body()
        name = text(d, "name", 3, 120, "Full name")
        email = email_of(d)
        password = str(d.get("password") or "")
        if len(password) < 6:
            raise ApiError("Password must be at least 6 characters")
        if db.query("SELECT id FROM users WHERE email = ?", (email,), one=True):
            raise ApiError("An account with this email already exists", 409)
        user_id, _ = db.execute("INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
                                (name, email, generate_password_hash(password)))
        db.commit()
        user = {"id": user_id, "name": name, "email": email, "phone": None, "is_admin": 0}
        return {"token": make_token(user), "user": public_user(user)}, 201

    @app.post("/api/auth/login")
    def login():
        d = body()
        email = email_of(d)
        u = db.query("SELECT * FROM users WHERE email = ?", (email,), one=True)
        if not u or not check_password_hash(u["password_hash"], str(d.get("password") or "")):
            raise ApiError("Wrong email or password", 401)
        return {"token": make_token(u), "user": public_user(u)}

    @app.get("/api/auth/me")
    @login_required
    def me():
        return {"user": public_user(g.user)}

    @app.patch("/api/auth/me")
    @login_required
    def update_me():
        d = body()
        name = text(d, "name", 3, 120, "Full name") if "name" in d else g.user["name"]
        phone = g.user["phone"]
        if "phone" in d:
            phone = str(d.get("phone") or "").strip()[:40] or None
        db.execute("UPDATE users SET name = ?, phone = ? WHERE id = ?", (name, phone, g.user["id"]))
        db.commit()
        return {"user": public_user({**g.user, "name": name, "phone": phone})}

    # --- coupons ---
    @app.post("/api/coupons/validate")
    def validate_coupon():
        c = find_coupon(text(body(), "code", label="Coupon code"))
        return {"code": c["code"], "rate": num(c["rate"])}

    # --- orders ---
    @app.post("/api/orders")
    def create_order():
        d = body()
        user = current_user(required=False)
        raw_items = d.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise ApiError("Your cart is empty")
        if len(raw_items) > 50:
            raise ApiError("Too many items in one order")
        customer = d.get("customer") or {}
        name = text(customer, "name", 3, 120, "Full name")
        email = email_of(customer)
        phone = text(customer, "phone", 7, 40, "Phone number")
        address = text(d, "address", 5, 400, "Address")
        delivery = DELIVERY.get(d.get("delivery"))
        if not delivery:
            raise ApiError("Choose a delivery option")
        payment = text(d, "payment", 3, 60, "Payment method")
        if re.search(r"\d{8,}", payment):
            raise ApiError("Never send card numbers to the API")
        coupon = find_coupon(d.get("coupon"))

        # Prices always come from the database, never from the browser.
        wanted = {}
        for it in raw_items:
            try:
                pid, qty = int(it["id"]), int(it["qty"])
            except (KeyError, TypeError, ValueError):
                raise ApiError("Invalid cart item")
            if not 1 <= qty <= MAX_QTY:
                raise ApiError(f"Quantity must be between 1 and {MAX_QTY}")
            color = str(it.get("color") or "")[:20]
            wanted.setdefault((pid, color), 0)
            wanted[(pid, color)] += qty
        ids = sorted({pid for pid, _ in wanted})
        rows = {r["id"]: r for r in db.query(
            f"SELECT * FROM products WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))}
        lines, per_product = [], {}
        for (pid, color), qty in wanted.items():
            p = rows.get(pid)
            if not p:
                raise ApiError("A product in your cart no longer exists", 409)
            colors = json.loads(p["colors"])
            lines.append({"product": p, "qty": qty, "color": color if color in colors else colors[0], "price": p["price"]})
            per_product[pid] = per_product.get(pid, 0) + qty
        for pid, qty in per_product.items():
            if rows[pid]["stock"] < qty:
                raise ApiError(f"Only {rows[pid]['stock']} left of {rows[pid]['name']}", 409)

        t = calc_totals(lines, coupon)
        grand_total = money(t["total"] + delivery["price"])
        order_id = "VX" + secrets.token_hex(4).upper()
        try:
            for pid, qty in per_product.items():
                # The stock check is repeated inside the UPDATE so two buyers can't take the last item.
                _, changed = db.execute("UPDATE products SET stock = stock - ? WHERE id = ? AND stock >= ?", (qty, pid, qty))
                if changed != 1:
                    raise ApiError(f"{rows[pid]['name']} just sold out", 409)
            db.execute(
                "INSERT INTO orders (id, user_id, customer_name, email, phone, address, delivery_id, delivery_fee, payment_method, "
                "coupon_code, subtotal, discount, shipping, tax, total, grand_total, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Processing', ?)",
                (order_id, user["id"] if user else None, name, email, phone, address, delivery["id"], delivery["price"], payment,
                 coupon["code"] if coupon else None, t["subtotal"], t["discount"], t["shipping"], t["tax"], t["total"], grand_total,
                 datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)))
            for l in lines:
                p = l["product"]
                db.execute("INSERT INTO order_items (order_id, product_id, name, price, qty, color, photo) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (order_id, p["id"], p["name"], p["price"], l["qty"], l["color"], json.loads(p["photos"])[0]))
            db.commit()
        except Exception:
            db.rollback()
            raise
        return {"order": load_order(order_id)}, 201

    @app.get("/api/orders")
    @login_required
    def my_orders():
        ids = db.query("SELECT id FROM orders WHERE user_id = ? ORDER BY created_at DESC, id DESC", (g.user["id"],))
        return {"orders": [load_order(r["id"]) for r in ids]}

    @app.get("/api/orders/<order_id>")
    def get_order(order_id):
        o = db.query("SELECT user_id, email FROM orders WHERE id = ?", (order_id.upper(),), one=True)
        user = current_user(required=False)
        email = (request.args.get("email") or "").strip().lower()
        allowed = o and ((user and (o["user_id"] == user["id"] or user["is_admin"])) or (email and email == o["email"]))
        if not allowed:
            raise ApiError("Order not found", 404)
        return {"order": load_order(order_id.upper())}

    # --- wishlist ---
    @app.get("/api/wishlist")
    @login_required
    def wishlist():
        rows = db.query("SELECT product_id FROM wishlist WHERE user_id = ? ORDER BY created_at", (g.user["id"],))
        return {"ids": [r["product_id"] for r in rows]}

    @app.put("/api/wishlist/<int:product_id>")
    @login_required
    def wishlist_add(product_id):
        if not db.query("SELECT id FROM products WHERE id = ?", (product_id,), one=True):
            raise ApiError("Product not found", 404)
        if not db.query("SELECT 1 AS x FROM wishlist WHERE user_id = ? AND product_id = ?", (g.user["id"], product_id), one=True):
            db.execute("INSERT INTO wishlist (user_id, product_id) VALUES (?, ?)", (g.user["id"], product_id))
            db.commit()
        return wishlist()

    @app.delete("/api/wishlist/<int:product_id>")
    @login_required
    def wishlist_remove(product_id):
        db.execute("DELETE FROM wishlist WHERE user_id = ? AND product_id = ?", (g.user["id"], product_id))
        db.commit()
        return wishlist()

    # --- contact & newsletter ---
    @app.post("/api/contact")
    def contact():
        d = body()
        db.execute("INSERT INTO messages (name, email, subject, message) VALUES (?, ?, ?, ?)",
                   (text(d, "name", 2, 120, "Name"), email_of(d), str(d.get("subject") or "")[:160],
                    text(d, "message", 10, 5000, "Message")))
        db.commit()
        return {"ok": True}, 201

    @app.post("/api/newsletter")
    def newsletter():
        email = email_of(body())
        if not db.query("SELECT email FROM subscribers WHERE email = ?", (email,), one=True):
            db.execute("INSERT INTO subscribers (email) VALUES (?)", (email,))
            db.commit()
        return {"ok": True}, 201

    # --- admin (the store owner) ---
    @app.get("/api/admin/orders")
    @admin_required
    def admin_orders():
        ids = db.query("SELECT id FROM orders ORDER BY created_at DESC, id DESC")
        return {"orders": [load_order(r["id"]) for r in ids]}

    @app.patch("/api/admin/orders/<order_id>")
    @admin_required
    def admin_update_order(order_id):
        status = body().get("status")
        if status not in ORDER_STATUSES:
            raise ApiError("Status must be one of: " + ", ".join(ORDER_STATUSES))
        _, n = db.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id.upper()))
        if not n:
            raise ApiError("Order not found", 404)
        db.commit()
        return {"order": load_order(order_id.upper())}

    @app.patch("/api/admin/products/<int:product_id>")
    @admin_required
    def admin_update_product(product_id):
        d = body()
        sets, params = [], []
        for key, col in (("price", "price"), ("oldPrice", "old_price"), ("stock", "stock")):
            if key in d:
                v = d[key]
                if v is not None and (not isinstance(v, (int, float)) or v < 0):
                    raise ApiError(f"{key} must be a positive number")
                sets.append(f"{col} = ?"); params.append(v)
        if not sets:
            raise ApiError("Nothing to update")
        _, n = db.execute(f"UPDATE products SET {', '.join(sets)} WHERE id = ?", (*params, product_id))
        if not n:
            raise ApiError("Product not found", 404)
        db.commit()
        return {"product": product_json(db.query("SELECT * FROM products WHERE id = ?", (product_id,), one=True))}

    @app.get("/api/admin/messages")
    @admin_required
    def admin_messages():
        return {"messages": [{**m, "created_at": str(m["created_at"])} for m in
                             db.query("SELECT * FROM messages ORDER BY created_at DESC, id DESC")]}


# ---------- command line ----------

def seed_catalog():
    data = json.loads((HERE / "data" / "catalog.json").read_text(encoding="utf-8"))
    for i, c in enumerate(data["categories"]):
        db.execute("INSERT INTO categories (id, name, sort_order) VALUES (?, ?, ?)", (c["id"], c["name"], i))
    for p in data["products"]:
        db.execute(
            "INSERT INTO products (id, slug, name, brand, category_id, price, old_price, rating, reviews, stock, badge, is_new, "
            "short_description, photos, colors, features, specs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (p["id"], p["slug"], p["name"], p["brand"], p["category"], p["price"], p.get("oldPrice"), p["rating"], p["reviews"],
             p.get("stock", 24), p.get("badge"), 1 if p.get("isNew") else 0, p.get("short", ""),
             json.dumps(p["photos"]), json.dumps(p["colors"]), json.dumps(p["features"]), json.dumps(p["specs"])))
    for code, rate in (("VOLT10", "0.10"), ("WELCOME15", "0.15")):
        db.execute("INSERT INTO coupons (code, rate) VALUES (?, ?)", (code, rate))
    db.commit()
    return len(data["products"])


def register_cli(app):
    @app.cli.command("init-db")
    def init_db():
        """Create the tables and load the product catalogue (deletes existing data)."""
        db.run_schema()
        n = seed_catalog()
        click.echo(f"Database ready: {n} products, 6 categories, 2 coupons.")

    @app.cli.command("create-admin")
    @click.argument("email")
    def create_admin(email):
        """Make an existing account an admin:  flask --app app create-admin you@example.com"""
        _, n = db.execute("UPDATE users SET is_admin = 1 WHERE email = ?", (email.strip().lower(),))
        db.commit()
        click.echo("Done." if n else "No account with that email – register on the store first.")


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)

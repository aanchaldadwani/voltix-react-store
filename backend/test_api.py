"""API tests – run with:  pytest -q   (uses a temporary SQLite database)."""
import pytest

import db
from app import create_app, seed_catalog


@pytest.fixture()
def client(tmp_path):
    app = create_app({"DATABASE_URL": f"sqlite:///{tmp_path / 'test.db'}", "SECRET_KEY": "test-secret-key-that-is-long-enough-for-hs256", "TESTING": True})
    with app.app_context():
        db.run_schema()
        seed_catalog()
    return app.test_client()


def register(client, email="sara@example.com", name="Sara Khan", password="secret123"):
    r = client.post("/api/auth/register", json={"name": name, "email": email, "password": password})
    assert r.status_code == 201, r.json
    return r.json["token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


ORDER = {
    "customer": {"name": "Sara Khan", "email": "sara@example.com", "phone": "+92 300 1234567"},
    "address": "12 Main Boulevard, Lahore 54000, Pakistan",
    "delivery": "express",
    "payment": "Cash on delivery",
}


def test_health_and_catalogue(client):
    assert client.get("/api/health").json["status"] == "ok"
    r = client.get("/api/products")
    assert r.json["count"] == 20
    p = r.json["products"][0]
    assert {"id", "slug", "price", "oldPrice", "photos", "colors", "specs", "stock"} <= set(p)
    assert client.get("/api/products?category=audio").json["count"] >= 1
    assert all(x["brand"] == "Halden" for x in client.get("/api/products?brand=Halden").json["products"])
    prices = [x["price"] for x in client.get("/api/products?sort=price_asc").json["products"]]
    assert prices == sorted(prices)
    assert client.get("/api/products/h700-noise-cancelling-headphones").json["product"]["price"] == 149
    assert client.get("/api/products/nope").status_code == 404
    assert len(client.get("/api/categories").json["categories"]) == 6


def test_register_login_me(client):
    token = register(client)
    assert client.get("/api/auth/me", headers=auth(token)).json["user"]["email"] == "sara@example.com"
    assert client.post("/api/auth/register", json={"name": "Sara Two", "email": "SARA@example.com", "password": "secret123"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "sara@example.com", "password": "wrong"}).status_code == 401
    ok = client.post("/api/auth/login", json={"email": "Sara@Example.com", "password": "secret123"})
    assert ok.status_code == 200 and ok.json["token"]
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers=auth("bad.token.here")).status_code == 401


def test_order_totals_come_from_server(client):
    token = register(client)
    # The browser says the price is $1 – the server must ignore that.
    items = [{"id": 1, "qty": 2, "color": "#0b0f19", "price": 1}, {"id": 2, "qty": 1, "color": "#6b4f3a"}]
    r = client.post("/api/orders", json={**ORDER, "items": items, "coupon": "volt10"}, headers=auth(token))
    assert r.status_code == 201, r.json
    o = r.json["order"]
    # 2 x 149 + 89 = 387; 10% off = 38.70; free shipping; tax 5% of 348.30 = 17.42 (rounded); express +15
    assert o["totals"] == {"subtotal": 387, "discount": 38.7, "shipping": 0, "tax": 17.42, "total": 365.72, "count": 3}
    assert o["grandTotal"] == 380.72
    assert o["status"] == "Processing" and o["delivery"]["id"] == "express"
    assert client.get("/api/products/h700-noise-cancelling-headphones").json["product"]["stock"] == 22
    mine = client.get("/api/orders", headers=auth(token)).json["orders"]
    assert [x["id"] for x in mine] == [o["id"]]


def test_small_order_pays_shipping(client):
    r = client.post("/api/orders", json={**ORDER, "delivery": "standard", "items": [{"id": 19, "qty": 1, "color": "#0b0f19"}]})
    t = r.json["order"]["totals"]
    assert t["shipping"] == 9 and t["total"] == 81.45  # 69 + 9 + 3.45 tax


def test_order_validation_and_stock(client):
    assert client.post("/api/orders", json={**ORDER, "items": []}).status_code == 400
    assert client.post("/api/orders", json={**ORDER, "items": [{"id": 1, "qty": 11}]}).status_code == 400
    assert client.post("/api/orders", json={**ORDER, "items": [{"id": 999, "qty": 1}]}).status_code == 409
    assert client.post("/api/orders", json={**ORDER, "coupon": "FAKE", "items": [{"id": 1, "qty": 1}]}).status_code == 400
    assert client.post("/api/orders", json={**ORDER, "payment": "4242424242424242", "items": [{"id": 1, "qty": 1}]}).status_code == 400
    bad = {**ORDER, "customer": {**ORDER["customer"], "email": "not-an-email"}, "items": [{"id": 1, "qty": 1}]}
    assert client.post("/api/orders", json=bad).status_code == 400
    # Stock is 24: two orders of 10 work, the third order of 10 is refused.
    for _ in range(2):
        assert client.post("/api/orders", json={**ORDER, "items": [{"id": 3, "qty": 10}]}).status_code == 201
    r = client.post("/api/orders", json={**ORDER, "items": [{"id": 3, "qty": 10}]})
    assert r.status_code == 409 and "Only 4 left" in r.json["error"]


def test_order_privacy(client):
    o = client.post("/api/orders", json={**ORDER, "items": [{"id": 1, "qty": 1}]}).json["order"]
    assert client.get(f"/api/orders/{o['id']}").status_code == 404
    assert client.get(f"/api/orders/{o['id']}?email=someone@else.com").status_code == 404
    assert client.get(f"/api/orders/{o['id']}?email=sara@example.com").json["order"]["id"] == o["id"]
    other = register(client, email="ali@example.com", name="Ali Raza")
    assert client.get(f"/api/orders/{o['id']}", headers=auth(other)).status_code == 404


def test_wishlist(client):
    token = register(client)
    assert client.put("/api/wishlist/5", headers=auth(token)).json["ids"] == [5]
    assert client.put("/api/wishlist/5", headers=auth(token)).json["ids"] == [5]
    assert client.put("/api/wishlist/7", headers=auth(token)).json["ids"] == [5, 7]
    assert client.delete("/api/wishlist/5", headers=auth(token)).json["ids"] == [7]
    assert client.put("/api/wishlist/999", headers=auth(token)).status_code == 404
    assert client.get("/api/wishlist").status_code == 401


def test_coupon_contact_newsletter(client):
    assert client.post("/api/coupons/validate", json={"code": "welcome15"}).json == {"code": "WELCOME15", "rate": 0.15}
    assert client.post("/api/coupons/validate", json={"code": "nope"}).status_code == 400
    assert client.post("/api/contact", json={"name": "Sara", "email": "sara@example.com", "message": "Hi"}).status_code == 400
    assert client.post("/api/contact", json={"name": "Sara", "email": "sara@example.com", "subject": "Order", "message": "Where is my order please?"}).status_code == 201
    assert client.post("/api/newsletter", json={"email": "sara@example.com"}).status_code == 201
    assert client.post("/api/newsletter", json={"email": "sara@example.com"}).status_code == 201


def test_admin(client):
    token = register(client)
    o = client.post("/api/orders", json={**ORDER, "items": [{"id": 1, "qty": 1}]}, headers=auth(token)).json["order"]
    assert client.get("/api/admin/orders", headers=auth(token)).status_code == 403
    with client.application.app_context():
        db.execute("UPDATE users SET is_admin = 1 WHERE email = ?", ("sara@example.com",))
        db.commit()
    assert len(client.get("/api/admin/orders", headers=auth(token)).json["orders"]) == 1
    r = client.patch(f"/api/admin/orders/{o['id']}", json={"status": "Shipped"}, headers=auth(token))
    assert r.json["order"]["status"] == "Shipped"
    assert client.get("/api/orders", headers=auth(token)).json["orders"][0]["status"] == "Shipped"
    assert client.patch(f"/api/admin/orders/{o['id']}", json={"status": "Lost"}, headers=auth(token)).status_code == 400
    p = client.patch("/api/admin/products/1", json={"price": 139, "stock": 3}, headers=auth(token)).json["product"]
    assert p["price"] == 139 and p["stock"] == 3


def test_cors(client):
    r = client.options("/api/products", headers={"Origin": "https://aanchaldadwani.github.io", "Access-Control-Request-Method": "GET"})
    assert r.status_code == 204 and r.headers["Access-Control-Allow-Origin"] == "https://aanchaldadwani.github.io"
    r = client.get("/api/products", headers={"Origin": "https://evil.example"})
    assert "Access-Control-Allow-Origin" not in r.headers

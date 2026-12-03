# Voltix API – Flask + MySQL backend

The backend for the Voltix React store. It stores products, customer accounts, orders,
coupons, wishlists, contact messages and newsletter sign-ups in a **MySQL** database and
serves them to the React app as a JSON REST API.

**Stack:** Python 3.10+ · Flask · MySQL 8 (PyMySQL) · JWT login · Werkzeug password hashing · Gunicorn

## What it does

- **Products from the database.** Prices and stock shown in the store come from MySQL, so the shop owner can change a price without touching the React code.
- **Real accounts.** Register and log in with email and password. Passwords are stored hashed (never as plain text). Logins use a JWT token that lasts 7 days.
- **Secure orders.** The server works out every price, the coupon discount, shipping, tax and the delivery fee itself, using database prices. A changed price in the browser is ignored. Stock goes down when an order is placed, and the last item can't be sold twice.
- **Order history and tracking.** Signed-in customers see their orders and live status (Processing → Packed → Shipped → Delivered).
- **Wishlist synced to the account**, coupons checked by the server, contact form and newsletter saved to the database.
- **Admin endpoints** for the shop owner: see all orders, change an order's status, change a product's price or stock, read contact messages.
- **Never stores card numbers.** The API refuses any payment field that looks like a card number. (Real card payments would use Stripe Checkout.)

## Run it on your computer

1. Create the database in MySQL (MySQL Workbench, XAMPP or the `mysql` command line):

   ```sql
   CREATE DATABASE voltix CHARACTER SET utf8mb4;
   CREATE USER 'voltix_user'@'localhost' IDENTIFIED BY 'choose-a-password';
   GRANT ALL ON voltix.* TO 'voltix_user'@'localhost';
   ```

2. Install and configure the API:

   ```bash
   cd backend
   python -m venv .venv
   .venv\Scripts\activate          # Windows   (Mac/Linux: source .venv/bin/activate)
   pip install -r requirements.txt
   copy .env.example .env          # Mac/Linux: cp .env.example .env – then edit the values
   ```

   Set the variables from `.env` in your terminal (or use your editor's run settings):

   ```bash
   set DATABASE_URL=mysql://voltix_user:choose-a-password@localhost:3306/voltix
   set SECRET_KEY=any-long-random-text
   ```

   No MySQL yet? Skip `DATABASE_URL` and the API uses a local SQLite file instead, which is handy for a quick try.

3. Create the tables and load the 20 products, then start the server:

   ```bash
   flask --app app init-db
   flask --app app run --debug
   ```

   Open http://127.0.0.1:5000/api/health – you should see `{"status": "ok"}`.

4. Connect the React store. In the project root create a `.env` file with
   `VITE_API_URL=http://127.0.0.1:5000`, then `npm run dev`. Register, add something to the cart and check out:
   the order appears in the `orders` table.

5. Make yourself an admin (after registering on the store):

   ```bash
   flask --app app create-admin you@example.com
   ```

## Run the tests

```bash
pip install pytest
pytest -q
```

The 10 tests use a temporary SQLite database. They cover the catalogue and filters, register/login,
server-side order totals (including a fake price sent from the browser), stock limits, order privacy,
wishlist, coupons, contact, newsletter, admin rights and CORS.

## API

| Method | Endpoint | Login | What it does |
|---|---|---|---|
| GET | `/api/health` | – | Check the API and database are up |
| GET | `/api/products` | – | All products. Filters: `category`, `brand`, `q`, `min_price`, `max_price`, `in_stock=1`, `sort=price_asc\|price_desc\|rating\|newest` |
| GET | `/api/products/<slug>` | – | One product |
| GET | `/api/categories` | – | Categories with product counts |
| GET | `/api/brands` | – | Brands with product counts |
| POST | `/api/auth/register` | – | `{name, email, password}` → `{token, user}` |
| POST | `/api/auth/login` | – | `{email, password}` → `{token, user}` |
| GET / PATCH | `/api/auth/me` | ✓ | Get or update name and phone |
| POST | `/api/coupons/validate` | – | `{code}` → `{code, rate}` |
| POST | `/api/orders` | optional | Place an order: `{items:[{id, qty, color}], coupon, customer:{name, email, phone}, address, delivery, payment}` |
| GET | `/api/orders` | ✓ | The signed-in customer's orders |
| GET | `/api/orders/<id>` | ✓ or `?email=` | One order (only for its owner) |
| GET | `/api/wishlist` | ✓ | Saved product ids |
| PUT / DELETE | `/api/wishlist/<product_id>` | ✓ | Save / remove a product |
| POST | `/api/contact` | – | `{name, email, subject, message}` |
| POST | `/api/newsletter` | – | `{email}` |
| GET | `/api/admin/orders` | admin | All orders |
| PATCH | `/api/admin/orders/<id>` | admin | `{status}` – Processing, Packed, Shipped, Delivered or Cancelled |
| PATCH | `/api/admin/products/<id>` | admin | `{price, oldPrice, stock}` |
| GET | `/api/admin/messages` | admin | Contact form messages |

Send the login token as `Authorization: Bearer <token>`. Errors come back as `{"error": "message"}`
with a matching HTTP status (400, 401, 403, 404, 409).

## Put it online

The React store stays on GitHub Pages (or Netlify/Vercel). The API and MySQL need a server that runs
Python. One simple option is **Railway**, which hosts both in one project:

1. Create a Railway project from this GitHub repo and set the service's **root directory** to `backend`.
2. Add a **MySQL** database to the project.
3. In the API service's variables set:
   - `DATABASE_URL` – the MySQL connection URL Railway shows (it starts with `mysql://`)
   - `SECRET_KEY` – a long random string
   - `ALLOWED_ORIGINS` – where the store runs, e.g. `https://aanchaldadwani.github.io`
4. Start command: `gunicorn app:app` (already in the `Procfile`).
5. Run `flask --app app init-db` once from the Railway shell to create the tables.
6. Rebuild the React store with `VITE_API_URL=https://your-api.up.railway.app` and publish it.

Render, PythonAnywhere or any VPS work the same way: install `requirements.txt`, set the three
variables, run `init-db` once and start `gunicorn app:app`. Check each host's current pricing first.

## Files

```
backend/
  app.py            Flask app: routes, validation, order logic, CLI commands
  db.py             MySQL / SQLite connection helpers
  schema.sql        Tables: products, categories, users, orders, order_items, wishlist, coupons, messages, subscribers
  data/catalog.json The 20 products, 6 categories and 4 brands loaded by init-db
  test_api.py       Tests (pytest)
  requirements.txt  Python packages
  .env.example      Settings to copy into .env
  Procfile          Start command for Railway / Render / Heroku-style hosts
```

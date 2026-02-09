from fastapi import FastAPI, HTTPException, Depends, status
from fastapi.security import OAuth2PasswordBearer
from jose import jwt, JWTError  
import os
import psycopg
from psycopg.rows import dict_row
from app.auth import hash_password, verify_password, create_access_token

DATABASE_URL = os.getenv("DATABASE_URL")
SECRET_KEY = os.getenv("JWT_SECRET", "super-secret-key")  # Match the one in auth.py
ALGORITHM = "HS256"
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="users/login")

app = FastAPI()

def get_conn():
    return psycopg.connect(DATABASE_URL, autocommit=True, row_factory=psycopg.rows.dict_row)

def get_current_user(token: str = Depends(oauth2_scheme)):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id = payload.get("sub")
        
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
            
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT customer_id, email, role
            FROM customers
            WHERE customer_id = %s
        """, (user_id,))
        user = cur.fetchone()

    if not user:
        raise HTTPException(status_code=401, detail="Invalid user")

    return user

def require_admin(user: dict = Depends(get_current_user)):
    if user["role"] != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required"
        )
    return user

# Routes start here
@app.get("/")
def get_root():
    return {"msg": "Clothing Store v0.1"}

@app.get("/products")
def get_products():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT
                p.product_id,
                p.name AS product_name,
                c.name AS category_name,
                p.price,
                p.stock
            FROM products p
            INNER JOIN categories c ON p.category_id = c.category_id
            ORDER BY p.product_id;
        """)
        return cur.fetchall()

@app.post("/orders", status_code=201)
def create_order(data: dict):
    customer_id = data.get("customer_id")
    product_id = data.get("product_id")
    quantity = data.get("quantity")

    if not customer_id or not product_id or not quantity:
        raise HTTPException(status_code=400, detail="Missing customer_id, product_id or quantity")

    if quantity <= 0:
        raise HTTPException(status_code=400, detail="Quantity must be greater than 0")

    with get_conn() as conn:
        with conn.cursor() as cur:
            # Get product info
            cur.execute("""
                SELECT product_id, name, price, stock
                FROM products
                WHERE product_id = %s;
            """, (product_id,))
            product = cur.fetchone()

            if not product:
                raise HTTPException(status_code=404, detail="Product not found")

            if product["stock"] < quantity:
                raise HTTPException(status_code=400, detail="Not enough stock")

            total_price = product["price"] * quantity

            # Create order 
            cur.execute("""
                INSERT INTO orders (customer_id)
                VALUES (%s)
                RETURNING order_id, customer_id, order_date;
            """, (customer_id,))
            order = cur.fetchone()

            # Create order item 
            cur.execute("""
                INSERT INTO order_items (order_id, product_id, quantity)
                VALUES (%s, %s, %s);
            """, (order["order_id"], product_id, quantity))

            # Update stock
            cur.execute("""
                UPDATE products
                SET stock = stock - %s
                WHERE product_id = %s;
            """, (quantity, product_id))

            conn.commit()

            # Return response
            return {
                "order_id": order["order_id"],
                "customer_id": order["customer_id"],
                "order_date": str(order["order_date"]),
                "items": [
                    {
                        "product_id": product_id,
                        "product_name": product["name"],
                        "unit_price": float(product["price"]),
                        "quantity": quantity,
                        "total_price": float(total_price)
                    }
                ],
                "order_total": float(total_price)
            }

@app.get("/statistics/users")
def user_statistics(admin=Depends(require_admin)):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT
                c.customer_id,
                c.email,
                COUNT(o.order_id) AS order_count,
                COALESCE(SUM(oi.quantity * p.price), 0) AS total_spent
            FROM customers c
            LEFT JOIN orders o ON c.customer_id = o.customer_id
            LEFT JOIN order_items oi ON o.order_id = oi.order_id
            LEFT JOIN products p ON oi.product_id = p.product_id
            GROUP BY c.customer_id, c.email
            ORDER BY total_spent DESC;
        """)
        return cur.fetchall()

@app.get("/statistics/products")
def product_statistics():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT
                p.product_id,
                p.name AS product_name,
                COUNT(DISTINCT oi.order_id) AS order_count,
                SUM(oi.quantity) AS total_quantity_sold,
                SUM(oi.quantity * p.price) AS total_revenue,
                ROUND(AVG(p.price), 2) AS avg_price
            FROM products p
            INNER JOIN order_items oi ON p.product_id = oi.product_id
            INNER JOIN orders o ON oi.order_id = o.order_id
            GROUP BY p.product_id, p.name
            ORDER BY total_revenue DESC;
        """)
        return cur.fetchall()

@app.get("/statistics/summary")
def store_summary():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT
                COUNT(DISTINCT o.order_id) AS total_orders,
                SUM(oi.quantity) AS total_items_sold,
                SUM(oi.quantity * p.price) AS total_revenue,
                ROUND(SUM(oi.quantity * p.price) / COUNT(DISTINCT o.order_id), 2) AS avg_order_value
            FROM orders o
            INNER JOIN order_items oi ON o.order_id = oi.order_id
            INNER JOIN products p ON oi.product_id = p.product_id;
        """)
        return cur.fetchone()

@app.get("/statistics/categories")
def category_statistics():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT
                c.category_id,
                c.name AS category_name,
                SUM(oi.quantity) AS total_items_sold,
                SUM(oi.quantity * p.price) AS total_revenue
            FROM categories c
            INNER JOIN products p ON c.category_id = p.category_id
            INNER JOIN order_items oi ON p.product_id = oi.product_id
            INNER JOIN orders o ON oi.order_id = o.order_id
            GROUP BY c.category_id, c.name
            ORDER BY total_revenue DESC;
        """)
        return cur.fetchall()

@app.get("/statistics/top-customers")
def top_customers():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT
                c.customer_id,
                c.first_name,
                c.last_name,
                SUM(oi.quantity * p.price) AS total_spent
            FROM customers c
            INNER JOIN orders o ON c.customer_id = o.customer_id
            INNER JOIN order_items oi ON o.order_id = oi.order_id
            INNER JOIN products p ON oi.product_id = p.product_id
            GROUP BY c.customer_id, c.first_name, c.last_name
            ORDER BY total_spent DESC
            LIMIT 5;
        """)
        return cur.fetchall()

@app.get("/statistics/low-stock")
def low_stock_products():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT
                product_id,
                name,
                stock
            FROM products
            WHERE stock < 2
            ORDER BY stock ASC;
        """)
        return cur.fetchall()

@app.post("/users", status_code=201)
def create_user(data: dict):
    first_name = data.get("first_name")
    last_name = data.get("last_name")
    email = data.get("email")
    password = data.get("password")

    if not all([first_name, last_name, email, password]):
        raise HTTPException(status_code=400, detail="Missing fields")

    hashed_pw = hash_password(password)

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            INSERT INTO customers (first_name, last_name, email, password)
            VALUES (%s, %s, %s, %s)
            RETURNING customer_id, email, role;
        """, (first_name, last_name, email, hashed_pw))
        return cur.fetchone()

@app.post("/users/login")
def login(data: dict):
    email = data.get("email")
    password = data.get("password")

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT customer_id, email, password, role
            FROM customers
            WHERE email = %s;
        """, (email,))
        user = cur.fetchone()

        if not user or not verify_password(password, user["password"]):
            raise HTTPException(status_code=401, detail="Invalid credentials")

        token = create_access_token({
            "sub": user["customer_id"],
            "role": user["role"]
        })

        return {
            "access_token": token,
            "token_type": "bearer"
        }

@app.get("/myorders")
def get_my_orders(user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT o.order_id, o.order_date,
                   SUM(oi.quantity * p.price) AS total
            FROM orders o
            JOIN order_items oi ON o.order_id = oi.order_id
            JOIN products p ON oi.product_id = p.product_id
            WHERE o.customer_id = %s
            GROUP BY o.order_id;
        """, (user["customer_id"],))
        return cur.fetchall()

@app.delete("/users/{user_id}")
def delete_user(user_id: int, admin=Depends(require_admin)):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM customers WHERE customer_id = %s;", (user_id,))
        return {"msg": "User deleted"}
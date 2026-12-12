---
description: "Using rustmy with Flask, through Flask-SQLAlchemy or a rustmy.Pool."
---

# Flask

Flask runs each request on a thread of its server, so each one borrows a
pooled connection: from SQLAlchemy's pool through
[Flask-SQLAlchemy](https://flask-sqlalchemy.readthedocs.io), which takes the
[`mysql+rustmy` URL](sqlalchemy.md#url-arguments) (install
`rustmy[sqlalchemy]`), or from a [`rustmy.Pool`](../guide/pools.md) for plain
queries:

=== "Flask-SQLAlchemy"

    ```python
    from flask import Flask, abort
    from flask_sqlalchemy import SQLAlchemy
    from sqlalchemy import String
    from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


    class Base(DeclarativeBase):
        pass


    db = SQLAlchemy(model_class=Base)


    class Product(db.Model):
        __tablename__ = "products"

        id: Mapped[int] = mapped_column(primary_key=True)
        name: Mapped[str] = mapped_column(String(100))
        price: Mapped[float]


    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = (
        "mysql+rustmy://app:secret@db.internal/shop"
        "?ssl_mode=verify_identity&connect_timeout=5&read_timeout=30"
    )
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 3600}
    db.init_app(app)


    @app.get("/products/<int:product_id>")
    def product(product_id: int) -> dict[str, object]:
        row = db.session.get(Product, product_id)
        if row is None:
            abort(404)
        return {"id": row.id, "name": row.name, "price": row.price}
    ```

=== "rustmy.Pool"

    ```python
    import atexit

    import rustmy
    from flask import Flask, abort
    from rustmy.cursors import DictCursor

    pool = rustmy.Pool(
        minsize=2,
        maxsize=10,
        host="db.internal",
        user="app",
        password="secret",
        database="shop",
        ssl_mode="verify_identity",
        connect_timeout=5,
        read_timeout=30,
    )
    atexit.register(pool.close)
    app = Flask(__name__)


    @app.get("/products/<int:product_id>")
    def product(product_id: int) -> dict[str, object]:
        with pool.acquire(timeout=5) as conn, conn.cursor(DictCursor) as cursor:
            cursor.execute(
                "SELECT id, name, price FROM products WHERE id = %s", (product_id,)
            )
            row = cursor.fetchone()
        if row is None:
            abort(404)
        return row
    ```

    `acquire(timeout=5)` raises `rustmy.PoolTimeout` when no connection
    comes free in time, which an error handler can turn into a 503.

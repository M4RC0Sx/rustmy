---
description: "Using rustmy with FastAPI: a rustmy.aio pool or SQLAlchemy for plain queries, and SQLModel, blocking and asyncio."
---

# FastAPI

## Queries

=== "async def endpoints"

    Open a `rustmy.aio` pool in the lifespan and have each request borrow a
    connection from it:

    ```python
    from collections.abc import AsyncIterator
    from contextlib import asynccontextmanager

    from fastapi import FastAPI, HTTPException
    from rustmy import aio

    pool: aio.Pool


    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        global pool
        async with aio.create_pool(
            minsize=2,
            maxsize=20,
            host="db.internal",
            user="app",
            password="secret",
            database="shop",
            ssl_mode="verify_identity",
            connect_timeout=5,
            read_timeout=30,
        ) as pool:
            yield


    app = FastAPI(lifespan=lifespan)


    @app.get("/products/{product_id}")
    async def product(product_id: int) -> dict[str, object]:
        async with pool.acquire(timeout=5) as conn, conn.cursor(aio.DictCursor) as cursor:
            await cursor.execute(
                "SELECT id, name, price FROM products WHERE id = %s", (product_id,)
            )
            row = await cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404)
        return row
    ```

=== "def endpoints"

    Plain `def` endpoints run in FastAPI's thread pool, and each borrows a
    pooled connection, here from SQLAlchemy's pool:

    ```python
    from fastapi import FastAPI
    from sqlalchemy import create_engine, text

    engine = create_engine(
        "mysql+rustmy://app:secret@db.internal/shop"
        "?ssl_mode=verify_identity&connect_timeout=5&read_timeout=30",
        pool_size=10,
        pool_pre_ping=True,
        pool_recycle=3600,
    )
    app = FastAPI()


    @app.get("/products/{product_id}")
    def product(product_id: int) -> dict[str, object]:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT id, name, price FROM products WHERE id = :id"),
                {"id": product_id},
            ).one()
        return row._asdict()
    ```

The pool's `acquire(timeout=5)` raises `rustmy.PoolTimeout` when no
connection comes free in time, which an exception handler can turn into a 503.

## SQLModel

[SQLModel](https://sqlmodel.tiangolo.com) runs on SQLAlchemy, so it takes
the same [URLs](sqlalchemy.md#url-arguments): `mysql+rustmy` (or
`mariadb+rustmy`) with `rustmy[sqlalchemy]`, and `mysql+rustmy_async` with
`rustmy[sqlalchemy-asyncio]` and SQLModel's `AsyncSession`. Each request gets
a session from a dependency:

=== "async def endpoints"

    ```python
    from collections.abc import AsyncIterator
    from contextlib import asynccontextmanager
    from typing import Annotated

    from fastapi import Depends, FastAPI, HTTPException
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlmodel import Field, SQLModel
    from sqlmodel.ext.asyncio.session import AsyncSession


    class Product(SQLModel, table=True):
        id: int | None = Field(default=None, primary_key=True)
        name: str = Field(max_length=100, index=True)
        price: float


    engine = create_async_engine(
        "mysql+rustmy_async://app:secret@db.internal/shop"
        "?ssl_mode=verify_identity&connect_timeout=5&read_timeout=30",
        pool_size=10,
        pool_pre_ping=True,
        pool_recycle=3600,
    )


    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        yield
        await engine.dispose()


    async def get_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session


    SessionDep = Annotated[AsyncSession, Depends(get_session)]
    app = FastAPI(lifespan=lifespan)


    @app.post("/products")
    async def create_product(product: Product, session: SessionDep) -> Product:
        session.add(product)
        await session.commit()
        await session.refresh(product)
        return product


    @app.get("/products/{product_id}")
    async def read_product(product_id: int, session: SessionDep) -> Product:
        product = await session.get(Product, product_id)
        if product is None:
            raise HTTPException(status_code=404)
        return product
    ```

    `expire_on_commit=False` keeps the objects readable after `commit()`:
    reloading an expired attribute would need a query, which an asyncio
    session cannot run implicitly.

=== "def endpoints"

    ```python
    from collections.abc import Iterator
    from typing import Annotated

    from fastapi import Depends, FastAPI, HTTPException
    from sqlmodel import Field, Session, SQLModel, create_engine


    class Product(SQLModel, table=True):
        id: int | None = Field(default=None, primary_key=True)
        name: str = Field(max_length=100, index=True)
        price: float


    engine = create_engine(
        "mysql+rustmy://app:secret@db.internal/shop"
        "?ssl_mode=verify_identity&connect_timeout=5&read_timeout=30",
        pool_size=10,
        pool_pre_ping=True,
        pool_recycle=3600,
    )


    def get_session() -> Iterator[Session]:
        with Session(engine) as session:
            yield session


    SessionDep = Annotated[Session, Depends(get_session)]
    app = FastAPI()


    @app.post("/products")
    def create_product(product: Product, session: SessionDep) -> Product:
        session.add(product)
        session.commit()
        session.refresh(product)
        return product


    @app.get("/products/{product_id}")
    def read_product(product_id: int, session: SessionDep) -> Product:
        product = session.get(Product, product_id)
        if product is None:
            raise HTTPException(status_code=404)
        return product
    ```

- A `str` field without `max_length` becomes `VARCHAR(255)` on MySQL and
  MariaDB.
- SQLModel refuses `datetime` values without a time zone and stores them in
  UTC. In a `DATETIME` column without fractional seconds, MySQL rounds the
  microseconds and MariaDB truncates them; that is the server's doing, with
  any driver.

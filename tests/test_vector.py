"""``VECTOR`` columns (MySQL 9.0+, MariaDB 11.7+).

MySQL marks them with a type of their own, and they come back as
``array.array('f')``. MariaDB sends them as ``VARBINARY``, which nothing in
the protocol tells apart (not even its extended metadata), so there they
stay ``bytes``. Both servers store what an ``array('f')`` parameter sends.
"""

from __future__ import annotations

import array
import asyncio
import gc
import struct

from typing import TYPE_CHECKING
from typing import Any

import pytest

from hypothesis import HealthCheck
from hypothesis import given
from hypothesis import settings
from hypothesis import strategies as st

import rustmy

from rustmy import aio
from rustmy.constants import FIELD_TYPE
from rustmy.converters import literal
from rustmy.converters import to_vector


if TYPE_CHECKING:
    from collections.abc import Iterator

    from tests.conftest import Server


#: ``float32`` values: whatever a vector element can hold, NaN and
#: infinities aside (both servers refuse them).
FLOAT32 = st.floats(width=32, allow_nan=False, allow_infinity=False)
#: MariaDB also refuses a vector whose squared norm overflows ``float32``
#: (11.8 and 13.0): elements within 2**60 keep three of them well inside.
MARIADB_FLOAT32 = st.floats(width=32, min_value=-(2.0**60), max_value=2.0**60)


def f32(*values: float) -> array.array[float]:
    return array.array("f", values)


def is_mariadb(conn: rustmy.Connection) -> bool:
    return "MariaDB" in conn.get_server_info()


@pytest.fixture
def vconn(server: Server) -> Iterator[rustmy.Connection]:
    """A connection with a ``vec`` table, skipping servers without VECTOR."""
    conn = server.connect(autocommit=True)
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS vec")
    try:
        cur.execute(
            "CREATE TABLE vec (id INT PRIMARY KEY, v VECTOR(3), n VECTOR(2) NULL)"
        )
    except (rustmy.ProgrammingError, rustmy.OperationalError):
        # MySQL 8: a syntax error (1064); MariaDB before 11.7: unknown type
        # (4161).
        version = conn.get_server_info()
        conn.close()
        pytest.skip(f"{version} has no VECTOR type")
    yield conn
    cur.execute("DROP TABLE IF EXISTS vec")
    conn.close()


def from_text(conn: rustmy.Connection) -> str:
    return "VEC_FromText" if is_mariadb(conn) else "STRING_TO_VECTOR"


def stored(conn: rustmy.Connection, row_id: int) -> object:
    """The ``v`` column of row ``row_id``, as the server reads it back."""
    cur = conn.cursor()
    cur.execute("SELECT v FROM vec WHERE id = %s", (row_id,))
    row = cur.fetchone()
    assert row is not None
    return row[0]


def as_floats(value: object) -> list[float]:
    """A vector cell as floats: MariaDB's are bytes."""
    if isinstance(value, bytes):
        return list(to_vector(value))
    assert isinstance(value, array.array)
    return list(value)


def test_literal_is_binary() -> None:
    sql = literal(f32(1.5, -2.0))
    assert (
        sql
        == "_binary'"
        + struct.pack("<2f", 1.5, -2.0)
        .decode("utf-8", "surrogateescape")
        .replace("\0", "\\0")
        + "'"
    )


def test_other_arrays_are_refused() -> None:
    with pytest.raises(rustmy.ProgrammingError, match=r"array\('d'\)"):
        literal(array.array("d", [1.0]))


def test_to_vector() -> None:
    assert to_vector(struct.pack("<3f", 1.5, -2.0, 0.25)) == f32(1.5, -2.0, 0.25)


def test_values_come_back(vconn: rustmy.Connection) -> None:
    cur = vconn.cursor()
    cur.execute(f"INSERT INTO vec VALUES (1, {from_text(vconn)}('[1.5,-2,0.1]'), NULL)")
    cur.execute("SELECT v, n FROM vec")
    ((v, n),) = cur.fetchall()
    assert n is None
    if is_mariadb(vconn):
        assert v == struct.pack("<3f", 1.5, -2.0, 0.1)
        assert cur.description is not None
        assert cur.description[0][1] == FIELD_TYPE.VAR_STRING
    else:
        assert v == f32(1.5, -2.0, 0.1)
        assert v.typecode == "f"
        assert cur.description is not None
        assert cur.description[0][1] == FIELD_TYPE.VECTOR


@pytest.mark.parametrize(
    "cursorclass",
    [
        rustmy.cursors.Cursor,
        rustmy.cursors.DictCursor,
        rustmy.cursors.SSCursor,
        rustmy.cursors.SSDictCursor,
        rustmy.cursors.PreparedCursor,
        rustmy.cursors.PreparedDictCursor,
    ],
)
def test_every_cursor_gives_the_same(
    vconn: rustmy.Connection, cursorclass: type[rustmy.cursors.Cursor]
) -> None:
    vconn.cursor().execute(
        "INSERT INTO vec VALUES (1, %s, NULL)", (f32(0.5, 2.0, -3.0),)
    )
    cur = vconn.cursor(cursorclass)
    cur.execute("SELECT v, n FROM vec WHERE id = %s", (1,))
    row: Any = cur.fetchone()
    values = list(row.values()) if isinstance(row, dict) else list(row)
    cur.close()
    expected = (
        struct.pack("<3f", 0.5, 2.0, -3.0) if is_mariadb(vconn) else f32(0.5, 2.0, -3.0)
    )
    assert values == [expected, None]


@pytest.mark.parametrize("prepared", [False, True])
def test_rows_holding_vectors_stay_out_of_the_collector(
    vconn: rustmy.Connection, *, prepared: bool
) -> None:
    """An ``array`` refers to nothing but its type, so a tuple row holding
    one cannot be part of a cycle (see ``untrack`` in ``convert.rs``).
    """
    if is_mariadb(vconn):
        pytest.skip("MariaDB's vectors are bytes")
    vconn.cursor().execute("INSERT INTO vec VALUES (1, %s, NULL)", (f32(1, 2, 3),))
    cur = vconn.cursor(prepared=prepared)
    cur.execute("SELECT v, n FROM vec WHERE id = %s", (1,))
    (row,) = cur.fetchall()
    assert isinstance(row[0], array.array)
    assert gc.is_tracked(row[0])
    assert not gc.is_tracked(row)


@pytest.mark.parametrize("prepared", [False, True])
def test_array_parameters(vconn: rustmy.Connection, *, prepared: bool) -> None:
    cur = vconn.cursor(prepared=prepared)
    cur.execute("INSERT INTO vec (id, v) VALUES (%s, %s)", (1, f32(1.0, 2.5, -1e-3)))
    assert as_floats(stored(vconn, 1)) == list(f32(1.0, 2.5, -1e-3))


@pytest.mark.parametrize("prepared", [False, True])
def test_executemany(vconn: rustmy.Connection, *, prepared: bool) -> None:
    rows = [(i, f32(i, -i, i / 3)) for i in range(50)]
    cur = vconn.cursor(prepared=prepared)
    cur.executemany("INSERT INTO vec (id, v) VALUES (%s, %s)", rows)
    cur.execute("SELECT id, v FROM vec ORDER BY id")
    assert [(i, as_floats(v)) for i, v in cur.fetchall()] == [
        (i, list(v)) for i, v in rows
    ]


@pytest.mark.parametrize(
    "options",
    [{"binary_prefix": False}, {"charset": "gbk"}],
    ids=["no_binary_prefix", "gbk"],
)
def test_hex_literal(
    server: Server, vconn: rustmy.Connection, options: dict[str, Any]
) -> None:
    """Without ``_binary``, or in a multi-byte legacy character set, a vector
    goes as ``X'…'``: never as text in the connection's character set.
    """
    del vconn
    with server.connect(autocommit=True, **options) as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO vec (id, v) VALUES (1, %s)", (f32(0.0, 39.0, 92.0),))
        assert "X'" in (cur._executed or "")  # noqa: SLF001
        assert as_floats(stored(conn, 1)) == [0.0, 39.0, 92.0]


@pytest.mark.parametrize("prepared", [False, True])
def test_too_many_dimensions_are_the_servers_error(
    vconn: rustmy.Connection, *, prepared: bool
) -> None:
    """The driver does not check dimensions: ``VECTOR(3)`` is a maximum in
    MySQL and an exact size in MariaDB.
    """
    cur = vconn.cursor(prepared=prepared)
    with pytest.raises(rustmy.DataError):
        cur.execute("INSERT INTO vec (id, v) VALUES (%s, %s)", (1, f32(1, 2, 3, 4)))


def test_prepared_refuses_other_arrays(vconn: rustmy.Connection) -> None:
    cur = vconn.cursor(prepared=True)
    with pytest.raises(rustmy.ProgrammingError, match=r"array\('d'\)"):
        cur.execute("INSERT INTO vec (id, v) VALUES (%s, %s)", (1, array.array("d")))


def test_conv_keeps_bytes(server: Server, vconn: rustmy.Connection) -> None:
    """``conv={FIELD_TYPE.VECTOR: bytes}`` gives the raw bytes back."""
    vconn.cursor().execute("INSERT INTO vec (id, v) VALUES (1, %s)", (f32(1, 2, 3),))
    with server.connect(conv={FIELD_TYPE.VECTOR: bytes}) as conn:
        assert stored(conn, 1) == struct.pack("<3f", 1, 2, 3)


def test_asyncio(server: Server, vconn: rustmy.Connection) -> None:
    async def run() -> list[object]:
        conn = await aio.connect(**server.connect_args(autocommit=True))
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO vec (id, v) VALUES (%s, %s)", (1, f32(4, 5, 6))
                )
                await cur.execute("SELECT v, n FROM vec")
                row = await cur.fetchone()
            async with conn.cursor(prepared=True) as cur:
                await cur.execute("SELECT v FROM vec WHERE id = %s", (1,))
                prepared_row = await cur.fetchone()
        finally:
            await conn.ensure_closed()
        assert row is not None
        assert prepared_row is not None
        return [*row, prepared_row[0]]

    v, n, prepared = asyncio.run(run())
    expected = struct.pack("<3f", 4, 5, 6) if is_mariadb(vconn) else f32(4, 5, 6)
    assert [v, n, prepared] == [expected, None, expected]


# The fixture's table is rewritten by every example (REPLACE of one row).
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(data=st.data(), prepared=st.booleans())
def test_float32_round_trip(
    vconn: rustmy.Connection, data: st.DataObject, *, prepared: bool
) -> None:
    item = MARIADB_FLOAT32 if is_mariadb(vconn) else FLOAT32
    values = data.draw(st.lists(item, min_size=3, max_size=3))
    cur = vconn.cursor(prepared=prepared)
    cur.execute("REPLACE INTO vec (id, v) VALUES (%s, %s)", (1, f32(*values)))
    back = stored(vconn, 1)
    assert as_floats(back) == list(f32(*values))

"""PEP 249 cursors.

:class:`Cursor` and :class:`DictCursor` read the whole result set when
``execute`` runs; :class:`SSCursor` and :class:`SSDictCursor` stream it,
reading rows from the server in batches as they are fetched.
:class:`PreparedCursor` and :class:`PreparedDictCursor` run server-side
prepared statements (the binary protocol).
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any
from typing import ClassVar
from typing import TypeAlias

from rustmy.err import NotSupportedError
from rustmy.err import ProgrammingError


if TYPE_CHECKING:
    from collections.abc import Iterable
    from collections.abc import Iterator
    from collections.abc import Sequence
    from types import TracebackType

    from typing_extensions import Self

    from rustmy._core import Description
    from rustmy._core import QueryResult
    from rustmy._core import ResultStream
    from rustmy._core import StreamedResult
    from rustmy.connections import Connection
    from rustmy.converters import Params


Row: TypeAlias = tuple[Any, ...]
DictRow: TypeAlias = dict[str, Any]


class Cursor:
    """Buffered cursor: the whole result set is read when ``execute`` runs.

    Rows are read in batches with the GIL released and each batch is
    converted while the server sends the next one; the ``fetch*`` methods
    then just hand them out. Ctrl+C interrupts a long read between batches.
    """

    #: Default number of rows returned by :meth:`fetchmany`.
    arraysize: int = 1

    #: Largest statement :meth:`executemany` builds when batching inserts
    #: (PyMySQL's, under the 1 MiB ``max_allowed_packet`` of old servers).
    max_stmt_length: int = 1_024_000

    #: Statements :meth:`executemany` sends before reading their replies,
    #: when it cannot batch them into one (anything but ``INSERT … VALUES``).
    #: ``1`` sends each one after the previous reply.
    max_pipeline: int = 256

    #: Rows come back as dicts keyed by column name instead of tuples.
    _as_dict: ClassVar[bool] = False

    #: Approximate bytes of rows read from the socket per batch: the
    #: smallest size on par with the best in ``benches/cursors.py`` for both
    #: buffered and streaming cursors, and the only one as quick as
    #: mysqlclient to hand out the first row of a streamed result.
    _batch_bytes: ClassVar[int] = 4 * 1024

    def __init__(self, connection: Connection) -> None:
        self._connection: Connection | None = connection
        #: The columns of the current result set, one PEP 249 tuple each
        #: (``name``, ``type_code``, ``display_size``, ``internal_size``,
        #: ``precision``, ``scale``, ``null_ok``), or ``None`` when the last
        #: statement returned no rows. ``type_code`` compares equal to the
        #: type objects (``rustmy.STRING``…).
        self.description: Description | None = None
        #: Rows in the current result set, or rows the last statement
        #: affected; -1 before the first statement.
        self.rowcount: int = -1
        #: The ``AUTO_INCREMENT`` id the server reported for the last
        #: statement (the first row's, for a multi-row ``INSERT``; 0 if it
        #: generated none), or ``None`` after a statement that returned rows.
        self.lastrowid: int | None = None
        self._rows: tuple[Any, ...] = ()
        self._pos = 0
        # The last statement: a template and its arguments (interpolated on
        # demand by ``_executed``), or the exact bytes sent.
        self._last: tuple[str, Params] | bytes | None = None

    @property
    def connection(self) -> Connection:
        """The connection this cursor was created from."""
        return self._get_connection()

    @property
    def rownumber(self) -> int | None:
        """Index of the next row to fetch, or ``None`` without a result set."""
        return None if self.description is None else self._pos

    def close(self) -> None:
        """Close the cursor, not the connection: statements run on it
        afterwards raise :class:`~rustmy.err.ProgrammingError`.
        """
        self._discard()
        self._connection = None
        self._rows = ()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _get_connection(self) -> Connection:
        if self._connection is None:
            raise ProgrammingError(0, "cursor closed")
        return self._connection

    def _discard(self) -> None:
        """Drop the current result set before another one replaces it."""

    def _clear(self) -> None:
        """Forget the current result, so a statement that fails leaves none
        behind (fetching then raises instead of returning stale rows).
        """
        self._discard()
        self.description = None
        self._rows = ()
        self._pos = 0
        self.rowcount = -1

    def mogrify(self, query: str, args: Params = None) -> str:
        """Return the query exactly as :meth:`execute` would send it."""
        return self._get_connection()._mogrify(query, args)  # noqa: SLF001

    @property
    def _executed(self) -> str | None:
        """The last statement sent (built on demand)."""
        last = self._last
        if last is None:
            return None
        if isinstance(last, bytes):
            return self._get_connection()._decode_statement(last)  # noqa: SLF001
        query, args = last
        return self.mogrify(query, args)

    def execute(self, query: str, args: Params = None) -> int:
        """Run ``query``, interpolating ``args`` if given; return the rowcount.

        Without ``args`` the query is sent as is, so ``%`` needs no escaping.
        """
        connection = self._get_connection()
        self._clear()
        self._last = (query, args)
        self._set_result(self._run(connection, query, args))
        return self.rowcount

    def _run(self, connection: Connection, query: str, args: Params) -> QueryResult:
        return connection._execute(  # noqa: SLF001
            query, args, as_dict=self._as_dict, batch_bytes=self._batch_bytes
        )

    def executemany(self, query: str, seq_of_args: Iterable[Params]) -> int:
        """Run ``query`` once per item of ``seq_of_args``.

        A single-row ``INSERT``/``REPLACE … VALUES (…)`` is sent as multi-row
        statements of at most :attr:`max_stmt_length` bytes. Anything else
        (``UPDATE``, ``DELETE``…) runs once per item, pipelined: up to
        :attr:`max_pipeline` statements (and 16 KiB) go to the server before
        their replies are read, so a batch costs one round trip per window
        instead of one per statement. The server runs every statement it
        receives: if one fails, the rest of its window has already run when
        the error is raised (no further window is sent). Inside a
        transaction, ``rollback()`` undoes them all; with autocommit on, set
        :attr:`max_pipeline` to 1 to stop right at the failing statement.

        The cursor is left with the last statement's result. Returns the
        total number of affected rows.
        """
        connection = self._get_connection()
        self._clear()
        batched = connection._executemany(  # noqa: SLF001
            query, seq_of_args, self.max_stmt_length
        )
        if batched is not None:
            return self._set_batched(batched)
        return self._executemany_pipelined(connection, query, seq_of_args)

    def _set_batched(self, batched: tuple[int, int | None, bytes | None]) -> int:
        """The outcome of an ``executemany`` batched into multi-row INSERTs."""
        rowcount, lastrowid, last_statement = batched
        self.description = None
        self._rows = ()
        self._pos = 0
        self.rowcount = rowcount
        if lastrowid is not None:
            self.lastrowid = lastrowid
        if last_statement is not None:
            self._last = last_statement
        return rowcount

    def _executemany_pipelined(
        self, connection: Connection, query: str, seq_of_args: Iterable[Params]
    ) -> int:
        pipelined = connection._executemany_pipelined(  # noqa: SLF001
            query,
            seq_of_args,
            self.max_pipeline,
            as_dict=self._as_dict,
            batch_bytes=self._batch_bytes,
        )
        if pipelined is None:
            self.rowcount = 0
            return 0
        result, before, last_statement = pipelined
        self._set_result(result)
        self._last = last_statement
        self.rowcount += before
        return self.rowcount

    def callproc(self, procname: str, args: Sequence[Any] = ()) -> Sequence[Any]:
        """Call the stored procedure ``procname`` with ``args``.

        Arguments go through server variables named ``@_procname_n`` (``n``
        counting from 0), so OUT and INOUT values can be read afterwards with
        ``SELECT @_procname_0, …``. The procedure's own result sets come
        first, followed by the empty one of the ``CALL`` itself: read them
        all with :meth:`nextset`. Returns ``args`` unchanged.

        ``procname`` may name the database too (``db.proc``): the first dot
        separates them, so a procedure whose own name has a dot cannot be
        called this way. The variables keep the whole name
        (``@_db.proc_0``).
        """
        name = procname.replace("`", "``")
        if args:
            # The name is part of an interpolated template: keep its `%`.
            template = name.replace("%", "%%")
            assignments = ",".join(f"@`_{template}_{i}`=%s" for i in range(len(args)))
            self.execute(f"SET {assignments}", tuple(args))
        variables = ",".join(f"@`_{name}_{i}`" for i in range(len(args)))
        quoted = "`.`".join(name.split(".", 1))
        self.execute(f"CALL `{quoted}`({variables})")
        return args

    def nextset(self) -> bool | None:
        """Advance to the next result set of a multi-result query."""
        result = self._get_connection()._next_result(  # noqa: SLF001
            as_dict=self._as_dict, batch_bytes=self._batch_bytes
        )
        if result is None:
            return None
        self._set_result(result)
        return True

    def _set_result(self, result: QueryResult) -> None:
        description, rows, rowcount, lastrowid, _warnings = result
        self.description = description
        self._rows = () if rows is None else rows
        self._pos = 0
        self.rowcount = rowcount
        # PEP 249: None when the statement set no row id (it returned rows).
        self.lastrowid = None if description is not None else lastrowid

    def _check_result(self) -> None:
        if self.description is None:
            raise ProgrammingError(0, "no result set: execute a query first")

    def fetchone(self) -> Row | None:
        """The next row, or ``None`` when none are left.

        The ``fetch*`` methods raise :class:`~rustmy.err.ProgrammingError`
        when the last statement returned no result set.
        """
        self._check_result()
        if self._pos >= len(self._rows):
            return None
        row: Row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchmany(self, size: int | None = None) -> tuple[Row, ...]:
        """The next ``size`` rows (:attr:`arraysize` by default), fewer at
        the end of the result set, ``()`` once it is exhausted.
        """
        self._check_result()
        end = self._pos + (self.arraysize if size is None else size)
        rows = self._rows[self._pos : end]
        self._pos += len(rows)
        return rows

    def fetchall(self) -> tuple[Row, ...]:
        """Every remaining row, ``()`` if none are left."""
        self._check_result()
        # From the start, hand the (immutable) tuple itself over.
        rows = self._rows if self._pos == 0 else self._rows[self._pos :]
        self._pos = len(self._rows)
        return rows

    def scroll(self, value: int, mode: str = "relative") -> None:
        """Move to another row: ``value`` rows ahead (negative: back) in
        ``relative`` mode, row number ``value`` in ``absolute`` mode.

        Raises :class:`IndexError` if that row does not exist.
        """
        self._check_result()
        target = _scroll_target(self._pos, value, mode)
        if not 0 <= target < len(self._rows):
            msg = "out of range"
            raise IndexError(msg)
        self._pos = target

    def __iter__(self) -> Iterator[Row]:
        return iter(self.fetchone, None)

    def setinputsizes(self, sizes: object) -> None:
        """No-op, required by PEP 249."""

    def setoutputsize(self, size: object, column: object = None) -> None:
        """No-op, required by PEP 249."""


class DictCursor(Cursor):
    """Buffered cursor returning each row as a dict keyed by column name.

    A column name that repeats an earlier one becomes ``table.column`` (the
    table alias, empty for computed columns), as in other MySQL drivers.
    """

    _as_dict = True

    if TYPE_CHECKING:

        def fetchone(self) -> DictRow | None:  # type: ignore[override]
            """The next row as a dict, or ``None`` when none are left."""

        def fetchmany(self, size: int | None = None) -> tuple[DictRow, ...]:  # type: ignore[override]
            """The next ``size`` rows as dicts (see :meth:`Cursor.fetchmany`)."""

        def fetchall(self) -> tuple[DictRow, ...]:  # type: ignore[override]
            """Every remaining row as a dict."""

        def __iter__(self) -> Iterator[DictRow]: ...  # type: ignore[override]


class PreparedCursor(Cursor):
    """Buffered cursor running server-side prepared statements.

    The query's ``%s`` / ``%(name)s`` placeholders become ``?`` (``%%`` a
    literal ``%``) and it is prepared once per connection: the
    ``statement_cache_size`` most recent statements stay prepared. Parameters
    travel as typed values (the binary protocol), never as SQL text, so
    nothing depends on escaping. Rows come back as the same objects a
    :class:`Cursor` returns.

    A query without placeholders has nothing to bind and runs as with a
    :class:`Cursor`, through the text protocol: DDL and introspection
    statements behave as libraries expect (the server cannot prepare some of
    them, and answers others differently when prepared). One with
    placeholders the server cannot prepare raises its error (1295).

    Parameters are typed values only: a sequence (``IN %s``) or a type with
    a ``conv=`` encoder raises :class:`~rustmy.err.NotSupportedError`.
    """

    #: Largest statement :meth:`executemany` builds when batching inserts:
    #: smaller than a :class:`Cursor`'s, since the server prepares each
    #: statement and larger ones measured slower.
    max_stmt_length: int = 256 * 1024

    def _run(self, connection: Connection, query: str, args: Params) -> QueryResult:
        return connection._execute_prepared(  # noqa: SLF001
            query, args, as_dict=self._as_dict, batch_bytes=self._batch_bytes
        )

    def executemany(self, query: str, seq_of_args: Iterable[Params]) -> int:
        """Run the prepared ``query`` once per item of ``seq_of_args``.

        As with :meth:`Cursor.executemany`, a single-row ``INSERT``/
        ``REPLACE … VALUES (…)`` becomes multi-row statements (prepared, with
        the same number of rows each so that the statement is reused; at
        most :attr:`~Cursor.max_stmt_length` bytes of parameters), and other
        statements are pipelined: up to :attr:`~Cursor.max_pipeline`
        executions go to the server before their replies are read, and an
        error stops the batch at the end of its window. Returns the total
        number of affected rows; the cursor keeps the last execution's
        result.
        """
        connection = self._get_connection()
        self._clear()
        batched = connection._executemany_prepared_insert(  # noqa: SLF001
            query, seq_of_args, self.max_stmt_length
        )
        if batched is not None:
            return self._set_batched(batched)
        pipelined = connection._executemany_prepared(  # noqa: SLF001
            query,
            seq_of_args,
            self.max_pipeline,
            as_dict=self._as_dict,
            batch_bytes=self._batch_bytes,
        )
        if pipelined is None:
            self.rowcount = 0
            return 0
        result, before, last_statement = pipelined
        self._set_result(result)
        self._last = last_statement
        self.rowcount += before
        return self.rowcount


class PreparedDictCursor(PreparedCursor):
    """:class:`PreparedCursor` returning each row as a dict, as
    :class:`DictCursor` does."""

    _as_dict = True

    if TYPE_CHECKING:

        def fetchone(self) -> DictRow | None:  # type: ignore[override]
            """The next row as a dict, or ``None`` when none are left."""

        def fetchmany(self, size: int | None = None) -> tuple[DictRow, ...]:  # type: ignore[override]
            """The next ``size`` rows as dicts (see :meth:`Cursor.fetchmany`)."""

        def fetchall(self) -> tuple[DictRow, ...]:  # type: ignore[override]
            """Every remaining row as a dict."""

        def __iter__(self) -> Iterator[DictRow]: ...  # type: ignore[override]


def prepared_variant(cursorclass: type[Cursor]) -> type[Cursor]:
    """The prepared-statement version of ``cursorclass``
    (``cursor(prepared=True)``)."""
    if issubclass(cursorclass, PreparedCursor):
        return cursorclass
    if cursorclass is Cursor:
        return PreparedCursor
    if cursorclass is DictCursor:
        return PreparedDictCursor
    msg = f"no prepared-statement version of {cursorclass.__name__}"
    raise NotSupportedError(0, msg)


class SSCursor(Cursor):
    """Unbuffered cursor: rows stay on the server until they are fetched.

    For result sets too large to hold in memory, or to start processing
    before the last row arrives. Rows are read in batches of about 4 KiB
    with the GIL released, so memory use does not grow with the result set.

    Rules of the protocol, not of this driver:

    - The connection cannot run another command until every row has been
      read. One that does (from any cursor) first reads and discards the
      remaining rows, with a :class:`UserWarning`; fetching from this cursor
      afterwards raises :class:`~rustmy.err.ProgrammingError`. :meth:`close`
      (or leaving a ``with`` block) discards them silently.
    - :attr:`rowcount` is -1 for result sets: the size is unknown until the
      end.
    - :meth:`scroll` only moves forward.
    - Rows the client is slow to read keep the server waiting; past its
      ``net_write_timeout`` (60 s by default) it drops the connection.
    """

    def __init__(self, connection: Connection) -> None:
        super().__init__(connection)
        self._stream: ResultStream | None = None

    @property
    def rownumber(self) -> int | None:
        """Index of the next row to fetch, or ``None`` without a result set."""
        if self.description is None:
            return None
        return 0 if self._stream is None else self._stream.rownumber

    def _discard(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()

    def execute(self, query: str, args: Params = None) -> int:
        """Run ``query``, interpolating ``args`` if given; return the rowcount
        (-1 for a result set, whose size is unknown until the end).
        """
        connection = self._get_connection()
        self._clear()
        self._last = (query, args)
        self._set_stream(
            connection._execute_streamed(  # noqa: SLF001
                query, args, as_dict=self._as_dict, batch_bytes=self._batch_bytes
            )
        )
        return self.rowcount

    def _executemany_pipelined(
        self, connection: Connection, query: str, seq_of_args: Iterable[Params]
    ) -> int:
        pipelined = connection._executemany_pipelined_streamed(  # noqa: SLF001
            query,
            seq_of_args,
            self.max_pipeline,
            as_dict=self._as_dict,
            batch_bytes=self._batch_bytes,
        )
        if pipelined is None:
            self.rowcount = 0
            return 0
        result, before, last_statement = pipelined
        self._set_stream(result)
        self._last = last_statement
        # A result set's size is unknown until the end, as for execute().
        if self.rowcount != -1:
            self.rowcount += before
        return self.rowcount

    def nextset(self) -> bool | None:
        """Skip what is left of this result set and move to the next one."""
        connection = self._get_connection()
        self._discard()
        result = connection._next_result_streamed(  # noqa: SLF001
            as_dict=self._as_dict, batch_bytes=self._batch_bytes
        )
        if result is None:
            return None
        self._set_stream(result)
        return True

    def _set_stream(self, result: StreamedResult) -> None:
        description, stream, rowcount, lastrowid, _warnings = result
        self.description = description
        self._stream = stream
        self.rowcount = rowcount
        self.lastrowid = None if description is not None else lastrowid

    def _active(self) -> ResultStream:
        self._check_result()
        if self._stream is None:
            raise ProgrammingError(0, "result set closed")
        return self._stream

    def fetchone(self) -> Row | None:
        """The next row, or ``None`` at the end; another batch is read from
        the server when the rows received run out.
        """
        row: Row | None = self._active().fetchone()
        return row

    def fetchmany(self, size: int | None = None) -> tuple[Row, ...]:
        """The next ``size`` rows (:attr:`arraysize` by default), fewer at
        the end, reading more from the server as needed.
        """
        return self._active().fetchmany(self.arraysize if size is None else size)

    def fetchall(self) -> tuple[Row, ...]:
        """Fetch every remaining row into a list (iterate the cursor instead
        to keep memory flat).
        """
        return self._active().fetchall()

    def fetchall_unbuffered(self) -> Iterator[Row]:
        """Iterate the remaining rows one by one, as iterating the cursor
        does (PyMySQL compatibility).
        """
        return iter(self)

    def __iter__(self) -> Iterator[Row]:
        return self._active()

    def scroll(self, value: int, mode: str = "relative") -> None:
        """Skip forward to another row (see :meth:`Cursor.scroll`).

        Skipped rows are read but never converted. Moving backwards raises
        :class:`~rustmy.err.NotSupportedError`; :class:`IndexError` means the
        result set ended first, leaving the cursor at its end.
        """
        stream = self._active()
        current = stream.rownumber
        target = _scroll_target(current, value, mode)
        if target < current:
            raise NotSupportedError(0, "unbuffered cursors cannot scroll backwards")
        if stream.skip(target - current) < target - current:
            msg = "out of range"
            raise IndexError(msg)


class SSDictCursor(SSCursor):
    """Unbuffered cursor returning each row as a dict (see :class:`SSCursor`
    and :class:`DictCursor`).
    """

    _as_dict = True

    if TYPE_CHECKING:

        def fetchone(self) -> DictRow | None:  # type: ignore[override]
            """The next row as a dict, or ``None`` when none are left."""

        def fetchmany(self, size: int | None = None) -> tuple[DictRow, ...]:  # type: ignore[override]
            """The next ``size`` rows as dicts (see :meth:`Cursor.fetchmany`)."""

        def fetchall(self) -> tuple[DictRow, ...]:  # type: ignore[override]
            """Every remaining row as a dict."""

        def fetchall_unbuffered(self) -> Iterator[DictRow]:  # type: ignore[override]
            """Iterate the remaining rows one by one, as dicts."""

        def __iter__(self) -> Iterator[DictRow]: ...  # type: ignore[override]


def _scroll_target(current: int, value: int, mode: str) -> int:
    if mode == "relative":
        return current + value
    if mode == "absolute":
        return value
    raise ProgrammingError(0, f"unknown scroll mode {mode!r}")

"""PEP 249 type objects and constructors."""

import datetime as dt
import time


class FieldType:
    """Column type codes found in ``cursor.description[i][1]``."""

    DECIMAL = 0
    TINY = 1
    SHORT = 2
    LONG = 3
    FLOAT = 4
    DOUBLE = 5
    NULL = 6
    TIMESTAMP = 7
    LONGLONG = 8
    INT24 = 9
    DATE = 10
    TIME = 11
    DATETIME = 12
    YEAR = 13
    NEWDATE = 14
    VARCHAR = 15
    BIT = 16
    VECTOR = 242
    JSON = 245
    NEWDECIMAL = 246
    ENUM = 247
    SET = 248
    TINY_BLOB = 249
    MEDIUM_BLOB = 250
    LONG_BLOB = 251
    BLOB = 252
    VAR_STRING = 253
    STRING = 254
    GEOMETRY = 255


class DBAPISet(frozenset[int]):
    """Type object that compares equal to each of its type codes."""

    def __eq__(self, other: object) -> bool:
        if isinstance(other, int):
            return other in self
        return super().__eq__(other)

    def __ne__(self, other: object) -> bool:
        return not self == other

    __hash__ = frozenset.__hash__


#: Compares equal to the ``type_code`` of ``CHAR``, ``VARCHAR``, ``ENUM`` and
#: ``SET`` columns in :attr:`~rustmy.cursors.Cursor.description`.
STRING = DBAPISet(
    {FieldType.ENUM, FieldType.STRING, FieldType.VAR_STRING, FieldType.VARCHAR}
)
#: Compares equal to the ``type_code`` of ``BLOB``, ``GEOMETRY`` and ``BIT``
#: columns. ``TEXT`` columns match it too, and so does MariaDB's ``JSON`` (a
#: ``LONGTEXT``): the server reports them as ``BLOB`` with a character set.
#: MySQL's ``JSON`` matches no type object.
BINARY = DBAPISet(
    {
        FieldType.BLOB,
        FieldType.TINY_BLOB,
        FieldType.MEDIUM_BLOB,
        FieldType.LONG_BLOB,
        FieldType.GEOMETRY,
        FieldType.BIT,
    }
)
#: Compares equal to the ``type_code`` of integer, ``DECIMAL``, ``FLOAT``,
#: ``DOUBLE`` and ``YEAR`` columns.
NUMBER = DBAPISet(
    {
        FieldType.DECIMAL,
        FieldType.NEWDECIMAL,
        FieldType.TINY,
        FieldType.SHORT,
        FieldType.LONG,
        FieldType.INT24,
        FieldType.LONGLONG,
        FieldType.FLOAT,
        FieldType.DOUBLE,
        FieldType.YEAR,
    }
)
#: Compares equal to the ``type_code`` of ``DATE``, ``TIME``, ``DATETIME``
#: and ``TIMESTAMP`` columns.
DATETIME = DBAPISet(
    {
        FieldType.DATE,
        FieldType.NEWDATE,
        FieldType.TIME,
        FieldType.DATETIME,
        FieldType.TIMESTAMP,
    }
)
#: Matches no column: MySQL has no row id type.
ROWID = DBAPISet()

#: PEP 249's date constructor: :class:`datetime.date`.
Date = dt.date
#: PEP 249's time constructor: :class:`datetime.time`.
Time = dt.time
#: PEP 249's timestamp constructor: :class:`datetime.datetime`.
Timestamp = dt.datetime
#: PEP 249's binary constructor: :class:`bytes`.
Binary = bytes


# PEP 249 defines the *FromTicks constructors in local time.
def DateFromTicks(ticks: float) -> dt.date:  # noqa: N802
    """The local date of the Unix timestamp ``ticks``."""
    return dt.date(*time.localtime(ticks)[:3])


def TimeFromTicks(ticks: float) -> dt.time:  # noqa: N802
    """The local time of day of the Unix timestamp ``ticks``."""
    return dt.time(*time.localtime(ticks)[3:6])


def TimestampFromTicks(ticks: float) -> dt.datetime:  # noqa: N802
    """The Unix timestamp ``ticks`` as a naive local datetime."""
    return dt.datetime(*time.localtime(ticks)[:6])  # noqa: DTZ001

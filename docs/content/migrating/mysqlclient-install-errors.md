---
description: "Fix pip install mysqlclient on Linux and macOS: \"Can not find valid pkg-config name\", mysql.h or Python.h not found, missing gcc or libmariadb.so.3."
---

# Fixing `pip install mysqlclient` errors

mysqlclient has no wheels for Linux or macOS, so pip compiles it there. That
needs a C compiler, `pkg-config`, Python's headers and the MySQL or MariaDB
client headers; most errors mean that one of the four is missing. Install
them with the commands below and run `pip install mysqlclient` again.

On Windows there is nothing to compile: PyPI has wheels for 64-bit CPython
3.10 to 3.15, x64 and arm64.

## The fix for your system

=== "Debian / Ubuntu"

    ```sh
    sudo apt-get update
    sudo apt-get install build-essential pkg-config python3-dev default-libmysqlclient-dev
    pip install mysqlclient
    ```

    In Docker's official `python` images, leave out `sudo` and `python3-dev`:
    they already have the headers of their own Python.

=== "Fedora / RHEL"

    ```sh
    sudo dnf install gcc pkgconf-pkg-config python3-devel mariadb-connector-c-devel
    pip install mysqlclient
    ```

    The same packages work on Rocky Linux and AlmaLinux. If you use a Python
    other than the system's, install its own headers: `python3.12-devel` for
    `python3.12`.

=== "Alpine"

    ```sh
    apk add build-base pkgconf python3-dev mariadb-connector-c-dev
    pip install mysqlclient
    ```

    In Docker's official `python` images, leave out `python3-dev`: they
    already have the headers of their own Python.

=== "macOS"

    With [Homebrew](https://brew.sh):

    ```sh
    xcode-select --install   # the compiler, if you do not have it yet
    brew install mysql-client pkg-config
    export PKG_CONFIG_PATH="$(brew --prefix mysql-client)/lib/pkgconfig"
    pip install mysqlclient
    ```

    Homebrew does not link `mysql-client` into its main directories, so
    `pkg-config` only finds it through `PKG_CONFIG_PATH`.

Then check that it loads:

```sh
python -c "import MySQLdb"
```

No output means it works. mysqlclient's own instructions are in
[its README](https://github.com/PyMySQL/mysqlclient#install).

## What each error means

pip's last lines (`subprocess-exited-with-error`, `Failed building wheel for
mysqlclient`) only say that the build failed. The cause is further up, and is
usually one of these.

### `Can not find valid pkg-config name` { #pkg-config-name }

```text
Exception: Can not find valid pkg-config name.
Specify MYSQLCLIENT_CFLAGS and MYSQLCLIENT_LDFLAGS env vars manually
```

mysqlclient asks `pkg-config` where the client library is, and got no answer.
The lines above it say why:

- `returned non-zero exit status 127`: `pkg-config` itself is not installed.
- `returned non-zero exit status 1`: `pkg-config` runs, but the MySQL or
  MariaDB development package is missing. On macOS, `PKG_CONFIG_PATH` is not
  set.

Install what is missing [for your system](#the-fix-for-your-system). You do
not need to set the two variables the message names, unless the library is
somewhere `pkg-config` cannot know about.

### `pkg-config: not found` { #pkg-config-not-found }

```text
/bin/sh: 1: pkg-config: not found
```

The `pkg-config` program is missing. It comes in `pkg-config` on Debian and
Ubuntu, `pkgconf-pkg-config` on Fedora and RHEL, and `pkgconf` on Alpine. The
previous error follows it, and the client headers are often missing too.

### `mysql.h: No such file or directory` { #mysql-h }

```text
src/MySQLdb/_mysql.c:29:10: fatal error: mysql.h: No such file or directory
```

The compiler ran without finding the client headers. With mysqlclient 2.2 or
later this happens when `MYSQLCLIENT_CFLAGS` and `MYSQLCLIENT_LDFLAGS` are set
by hand and point to the wrong place, since they replace what `pkg-config`
says. Unset both and install the development package:
`default-libmysqlclient-dev` on Debian and Ubuntu, `mariadb-connector-c-devel`
on Fedora and RHEL, `mariadb-connector-c-dev` on Alpine.

### `Python.h: No such file or directory` { #python-h }

```text
src/MySQLdb/_mysql.c:56:10: fatal error: Python.h: No such file or directory
```

Python's headers are missing: `python3-dev` on Debian, Ubuntu and Alpine,
`python3-devel` on Fedora and RHEL. They must be those of the Python that runs
pip, so a `python3.12` that is not the system's needs `python3.12-dev` or
`python3.12-devel`.

### `No such file or directory: 'gcc'` { #gcc }

```text
error: [Errno 2] No such file or directory: 'gcc'
```

There is no C compiler. With a distribution's own Python the name can be
longer, such as `x86_64-linux-gnu-gcc`. Install `build-essential` on Debian
and Ubuntu, `gcc` on Fedora and RHEL, or `build-base` on Alpine. There, `gcc`
alone is not enough: it comes without the C library's headers, and the build
stops at `time.h: No such file or directory`.

### `mysql_config not found` { #mysql-config }

```text
OSError: mysql_config not found
```

You are installing mysqlclient 2.1 or older, which looks for the library with
`mysql_config` instead of `pkg-config`. On Linux, the packages above include
that program too. If nothing ties you to the old version, upgrade it.

### `Error loading MySQLdb module` in Django { #django }

```text
django.core.exceptions.ImproperlyConfigured: Error loading MySQLdb module.
Did you install mysqlclient?
```

Django could not import `MySQLdb`. Run `python -c "import MySQLdb"` with the
same Python that runs Django:

- `No module named 'MySQLdb'`: mysqlclient is not installed in that
  environment.
- `cannot open shared object file`: it is installed, but the library it needs
  is not. See the next error.

### `cannot open shared object file` { #shared-library }

```text
ImportError: libmariadb.so.3: cannot open shared object file: No such file or directory
```

mysqlclient was compiled, but the client library is not on the machine that
runs it, which is common in multi-stage Docker images. On Ubuntu the name is
`libmysqlclient.so.21` (24.04), and Alpine words it differently:
`Error loading shared library libmariadb.so.3`. Install the library, without
its headers:

| System | Package |
|---|---|
| Debian | `libmariadb3` |
| Ubuntu 24.04 | `libmysqlclient21` |
| Fedora, RHEL | `mariadb-connector-c` |
| Alpine | `mariadb-connector-c` |

## mysqlclient in a multi-stage Docker image

Compile in one stage and copy the wheel to the next. The final image needs no
compiler and no headers, but it does need the client library, `libmariadb3`:

```dockerfile title="Dockerfile"
FROM python:3.14-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential pkg-config default-libmysqlclient-dev
RUN pip wheel --no-cache-dir --wheel-dir /wheels mysqlclient

FROM python:3.14-slim
RUN apt-get update && apt-get install -y --no-install-recommends libmariadb3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl
```

Use the same base image in both stages, so that the wheel finds the Python and
the library it was built for. On Alpine, install
`build-base pkgconf mariadb-connector-c-dev` in the first stage and
`mariadb-connector-c` in the second.

## Or skip the compilation

rustmy, the driver this site documents, is an alternative to mysqlclient with
the same `MySQLdb` interface. It has wheels for Linux, macOS and Windows with
everything inside, so it needs no compiler, no headers and no client library,
in Docker images either:

```sh
pip install rustmy
```

=== "Django"

    Add this at the top of `settings.py`; `DATABASES` stays as it is:

    ```python title="settings.py"
    import rustmy

    rustmy.install_as_MySQLdb()
    ```

=== "SQLAlchemy"

    Install `rustmy[sqlalchemy]` and change the driver in the URL:

    ```python
    engine = create_engine("mysql+rustmy://app:secret@localhost/shop")
    ```

=== "MySQLdb"

    ```python
    import rustmy as MySQLdb
    ```

Most code runs unchanged, but there are
[deliberate differences](mysqlclient.md#what-differs-on-purpose) to read
first. The guides for [Django](../integrations/django.md) and
[SQLAlchemy](../integrations/sqlalchemy.md) have the details, and
[Performance](../performance.md) compares the two drivers.

## When to stay with mysqlclient

- **You want a long track record.** rustmy is a young project: it is tested
  extensively but has no long production history yet.
- **Another package requires `mysqlclient`.** pip will still download and
  compile it: `install_as_MySQLdb()` changes what Python imports, not what pip
  installs.
- **You use PyPy, or Python 3.9 or older.** rustmy supports CPython 3.10 and
  later only.
- **Your platform has no rustmy wheel**, such as FreeBSD or a 32-bit system.
  pip then compiles rustmy, which needs a Rust toolchain and a C compiler (see
  [Installation](../getting-started/installation.md)).

[Limitations](../project/limitations.md) lists the rest.

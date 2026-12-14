"""Create the local development database and apply its migrations."""

import os
import subprocess
import sys
import time

import pyodbc

DATABASE_NAME = "ChronoCampus_Development"


def _odbc_value(value: str) -> str:
    return "{" + value.replace("}", "}}") + "}"


def _master_connection_string(password: str) -> str:
    return (
        "DRIVER={ODBC Driver 18 for SQL Server};"
        "SERVER=db,1433;DATABASE=master;UID=sa;"
        f"PWD={_odbc_value(password)};Encrypt=yes;TrustServerCertificate=yes"
    )


def main() -> None:
    password = os.environ.get("MSSQL_SA_PASSWORD")
    if not password:
        raise RuntimeError("MSSQL_SA_PASSWORD must be set for database initialization")

    connection_string = _master_connection_string(password)
    deadline = time.monotonic() + 120
    while True:
        try:
            with pyodbc.connect(connection_string, timeout=5, autocommit=True) as db:
                db.execute(
                    "IF DB_ID(N'ChronoCampus_Development') IS NULL "
                    "CREATE DATABASE [ChronoCampus_Development]"
                )
            break
        except pyodbc.Error as exc:
            sqlstate = exc.args[0] if exc.args else ""
            if not (sqlstate.startswith("08") or sqlstate in {"HYT00", "HYT01"}):
                raise
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "SQL Server did not become available for database initialization"
                ) from exc
            time.sleep(2)

    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
    )


if __name__ == "__main__":
    main()

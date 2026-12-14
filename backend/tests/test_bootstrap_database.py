from app.bootstrap_database import _master_connection_string


def test_master_connection_string_escapes_odbc_password_delimiters():
    connection_string = _master_connection_string("strong;pass}word")

    assert "PWD={strong;pass}}word}" in connection_string

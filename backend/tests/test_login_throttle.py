from datetime import timedelta
from ipaddress import ip_network

import pytest
from conftest import PASSWORD
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.core.client_ip import client_ip
from app.core.config import Settings
from app.main import app

ADMIN = "admin@example.invalid"


def login(client, password=PASSWORD, email=ADMIN):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def browser(peer="testclient"):
    """Another browser for the app the client fixture configured, without cookies."""
    return TestClient(app, client=(peer, 50000))


@pytest.fixture
def small_limits(monkeypatch):
    monkeypatch.setattr("app.accounts.router.LOGIN_EMAIL_FAILURES", 3)
    monkeypatch.setattr("app.accounts.router.LOGIN_ACCOUNT_FAILURES", 4)
    monkeypatch.setattr("app.accounts.router.LOGIN_IP_FAILURES", 5)


@pytest.fixture
def rotating_clients(monkeypatch):
    """Every login appears to come from a new client address."""
    from app.accounts import router

    addresses = (f"198.51.100.{index}" for index in range(1, 255))
    monkeypatch.setattr(router, "request_ip", lambda request, **_: next(addresses))


def test_successful_logins_never_exhaust_the_limits(client, small_limits):
    for _ in range(7):
        assert login(client).status_code == 200


def test_failures_lock_a_new_browser_even_for_the_right_password(client, small_limits):
    for _ in range(3):
        assert login(client, "incorrect").status_code == 401
    assert login(client).status_code == 429


def test_owner_success_does_not_clear_failures_of_a_shared_client(
    client, small_limits
):
    owner = browser()
    for _ in range(2):
        assert login(client, "incorrect").status_code == 401
    # The owner signs in from the same address; the guesser's count stays.
    assert login(owner).status_code == 200
    assert login(client, "incorrect").status_code == 401
    assert login(client).status_code == 429
    assert login(owner).status_code == 200


def test_unknown_addresses_count_toward_the_ip_limit(client, small_limits):
    for index in range(5):
        email = f"unknown{index}@example.invalid"
        assert login(client, "incorrect", email).status_code == 401
    assert login(client).status_code == 429


def test_remembered_browser_skips_the_shared_limits(client, small_limits):
    owner = browser()
    assert login(owner).status_code == 200
    # Someone on the same network exhausts the address limit.
    for index in range(5):
        email = f"unknown{index}@example.invalid"
        assert login(client, "incorrect", email).status_code == 401
    assert login(client).status_code == 429
    assert login(owner).status_code == 200


def test_remembered_browser_still_has_its_own_limit(client, small_limits):
    assert login(client).status_code == 200
    for _ in range(3):
        assert login(client, "incorrect").status_code == 401
    assert login(client).status_code == 429
    # Dropping the cookie only moves the guesser to the shared limits.
    client.cookies.clear()
    assert login(client).status_code == 200


def test_guesses_spread_over_clients_hit_the_account_limit(
    client, small_limits, rotating_clients
):
    owner = browser()
    assert login(owner).status_code == 200
    for _ in range(4):
        assert login(client, "incorrect").status_code == 401
    # Every new client is refused, but the owner's browser is remembered.
    assert login(browser()).status_code == 429
    assert login(owner).status_code == 200


def test_guesses_from_another_client_cannot_lock_the_owner_out(
    client, small_limits, monkeypatch
):
    from app.accounts import router

    source = {"ip": "198.51.100.66"}
    monkeypatch.setattr(router, "request_ip", lambda request, **_: source["ip"])
    for _ in range(3):
        assert login(client, "incorrect").status_code == 401
    assert login(client).status_code == 429
    source["ip"] = "203.0.113.10"
    assert login(client).status_code == 200


def test_device_cookie_is_bound_to_the_account_and_password(monkeypatch):
    from app.accounts import router
    from app.db.models import Account

    account = Account(id=7, password_hash="pbkdf2_sha256$600000$a$b")
    token = router.device_token(account)
    assert router.remembered_device(token, account)
    assert not router.remembered_device(None, account)
    assert not router.remembered_device(token, None)
    assert not router.remembered_device(token, Account(id=8, password_hash=account.password_hash))
    assert not router.remembered_device(token, Account(id=7, password_hash="changed"))
    account_id, expires, signature = token.split(".")
    # Respelling a valid cookie still names the same browser and counter.
    for respelled in (f"0{token}", f"+{token}", f"{account_id}.0{expires}.{signature}"):
        assert router.remembered_device(respelled, account) == f"{account_id}.{expires}"
    flipped = "1" if signature[-1] == "0" else "0"
    for forged in (
        f"{account_id}.{int(expires) + 1}.{signature}",
        f"{account_id}.{expires}.{signature[:-1]}{flipped}",
        f"{account_id}.{expires}.é{signature[1:]}",
        "7.not-a-time.x",
        "7.1",
    ):
        assert not router.remembered_device(forged, account)
    later = router.utc_now() + timedelta(days=router.DEVICE_DAYS + 1)
    monkeypatch.setattr(router, "utc_now", lambda: later)
    assert not router.remembered_device(token, account)


def test_password_change_forgets_remembered_browsers(admin_client, small_limits):
    response = admin_client.post(
        "/api/auth/change-password",
        json={"current_password": PASSWORD, "password": "Different-password-2026!"},
    )
    assert response.status_code == 204
    for index in range(5):
        email = f"unknown{index}@example.invalid"
        assert login(admin_client, "incorrect", email).status_code == 401
    assert login(admin_client, "Different-password-2026!").status_code == 429


def test_trusted_proxy_forwards_the_client_to_login_limits(
    client, small_limits, monkeypatch
):
    from app.accounts import router

    settings = router.get_settings().model_copy(update={"trusted_proxies": ["10.0.0.0/8"]})
    monkeypatch.setattr(router, "get_settings", lambda: settings)
    proxy = browser("10.0.0.2")

    def attempt(client_address, password):
        return proxy.post(
            "/api/auth/login",
            json={"email": ADMIN, "password": password},
            headers={"x-forwarded-for": client_address},
        )

    for _ in range(3):
        assert attempt("203.0.113.9", "incorrect").status_code == 401
    assert attempt("203.0.113.9", PASSWORD).status_code == 429
    assert attempt("198.51.100.7", PASSWORD).status_code == 200


def test_forged_forwarding_from_an_untrusted_peer_is_ignored(client, small_limits):
    direct = browser("198.51.100.7")
    for index in range(3):
        response = direct.post(
            "/api/auth/login",
            json={"email": ADMIN, "password": "incorrect"},
            headers={"x-forwarded-for": f"203.0.113.{index}"},
        )
        assert response.status_code == 401
    assert login(direct).status_code == 429


def test_login_groups_ipv6_clients_by_network(client, small_limits):
    for _ in range(3):
        assert login(browser("2001:db8::1"), "incorrect").status_code == 401
    assert login(browser("2001:db8::2")).status_code == 429
    assert login(browser("2001:db8:0:1::1")).status_code == 200


def test_other_limits_key_each_ipv6_host_separately(monkeypatch):
    from app.accounts import router

    monkeypatch.setattr(router, "get_settings", lambda: Settings(_env_file=None))
    request = request_from("2001:db8::1")
    assert router.request_ip(request) == "2001:db8::1"
    assert router.request_ip(request, ipv6_prefix=64) == "2001:db8::/64"


def test_unknown_verification_tokens_are_rejected_before_hashing(client, monkeypatch):
    from app.accounts import router

    def never(*args):
        raise AssertionError("hashed for an invalid token")

    monkeypatch.setattr(router, "password_hash", never)
    response = client.post(
        "/api/auth/verify-email",
        json={"token": "not-a-token", "password": "Long-enough-password-1"},
    )
    assert response.status_code == 400
    assert response.json() == {"detail": "invalid_verification_token"}


def test_password_change_rejected_if_deactivated_while_hashing(
    admin_client, database, monkeypatch
):
    from app.accounts import router
    from app.db.models import Account

    original_hash = router.password_hash

    def hash_then_deactivate(*args):
        result = original_hash(*args)
        admin = database.query(Account).filter_by(email=ADMIN).one()
        admin.is_active = False
        database.commit()
        return result

    monkeypatch.setattr(router, "password_hash", hash_then_deactivate)
    response = admin_client.post(
        "/api/auth/change-password",
        json={"current_password": PASSWORD, "password": "Different-password-2026!"},
    )
    assert response.status_code == 401
    database.expire_all()
    admin = database.query(Account).filter_by(email=ADMIN).one()
    assert router.verify_password(PASSWORD, admin.password_hash)


def test_guesses_already_hashing_get_no_verdict_after_the_limit(
    client, small_limits, monkeypatch
):
    from app.accounts import router

    for _ in range(2):
        assert login(client, "incorrect").status_code == 401
    original_verify = router.verify_password
    raced = []

    def verify_while_another_guess_fails(*args):
        # Another request records the third failure while this one hashes.
        if not raced:
            raced.append(True)
            assert login(client, "incorrect").status_code == 401
        return original_verify(*args)

    monkeypatch.setattr(router, "verify_password", verify_while_another_guess_fails)
    assert login(client).status_code == 429


def test_password_hashing_never_holds_the_shared_lock(client, monkeypatch):
    events = []
    from app.accounts import router

    original_lock, original_verify = router.lock_revision, router.verify_password

    def lock(db, **kwargs):
        events.append("lock")
        return original_lock(db, **kwargs)

    def verify(*args):
        events.append("verify")
        return original_verify(*args)

    monkeypatch.setattr(router, "lock_revision", lock)
    monkeypatch.setattr(router, "verify_password", verify)
    for password, status in (("incorrect", 401), (PASSWORD, 200)):
        events.clear()
        assert login(client, password).status_code == status
        # Hash first; the lock is taken only for the short write afterwards.
        assert events == ["verify", "lock"]


def test_password_change_after_proof_is_rejected(admin_client, database, monkeypatch):
    from app.accounts import router
    from app.core.security import password_hash
    from app.db.models import Account

    original_verify = router.verify_password

    def verify_then_race(*args):
        result = original_verify(*args)
        admin = database.query(Account).filter_by(email=ADMIN).one()
        admin.password_hash = password_hash("Concurrent-password-2026!")
        database.commit()
        return result

    monkeypatch.setattr(router, "verify_password", verify_then_race)
    response = admin_client.post(
        "/api/auth/change-password",
        json={"current_password": PASSWORD, "password": "Different-password-2026!"},
    )
    assert response.status_code == 400
    assert response.json() == {"detail": "invalid_credentials"}


def request_from(peer, *forwarded):
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded]
    client = None if peer is None else (peer, 1234)
    return Request({"type": "http", "client": client, "headers": headers})


PROXIES = [ip_network("10.0.0.0/8"), ip_network("192.0.2.1/32")]


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        # Without trusted proxies the header is ignored, even if forged.
        ("198.51.100.7", ("203.0.113.9",), "198.51.100.7"),
        # The nearest untrusted hop wins; values left of it may be forged.
        ("10.0.0.2", ("1.1.1.1, 203.0.113.9",), "203.0.113.9"),
        ("10.0.0.2", ("203.0.113.9, 192.0.2.1",), "203.0.113.9"),
        # Repeated headers are joined in order.
        ("10.0.0.2", ("1.1.1.1", "203.0.113.9"), "203.0.113.9"),
        # A trusted proxy that forwards nothing is the client.
        ("10.0.0.2", (), "10.0.0.2"),
        # Never trust anything left of a malformed hop.
        ("10.0.0.2", ("203.0.113.9, not-an-ip",), "10.0.0.2"),
        # Login groups IPv6 clients by /64.
        ("2001:db8::1", (), "2001:db8::/64"),
        ("2001:db8::1:2", (), "2001:db8::/64"),
        # Proxies that append ports (IIS ARR, gateways) still identify the client.
        ("10.0.0.2", ("203.0.113.9:51234",), "203.0.113.9"),
        ("10.0.0.2", ("[2001:db8:1::5]:443",), "2001:db8:1::/64"),
        # Dual-stack sockets report a trusted IPv4 proxy as IPv4-mapped IPv6.
        ("::ffff:10.0.0.2", ("203.0.113.9",), "203.0.113.9"),
        ("::ffff:198.51.100.7", (), "198.51.100.7"),
        # Raw peer text is never a key: every such peer shares one.
        ("testclient", ("203.0.113.9",), "unknown"),
        ("attacker-chosen", (), "unknown"),
        # Without a peer (a Unix socket) the header is untrusted by default.
        (None, ("203.0.113.9",), "unknown"),
    ],
)
def test_client_ip_trusts_only_configured_proxies(peer, forwarded, expected):
    request = request_from(peer, *forwarded)
    assert client_ip(request, PROXIES, ipv6_prefix=64) == expected


def test_client_ip_keys_ipv6_hosts_by_default():
    assert client_ip(request_from("2001:db8::1"), PROXIES) == "2001:db8::1"
    request = request_from("10.0.0.2", "[2001:db8:1::5]:443")
    assert client_ip(request, PROXIES) == "2001:db8:1::5"


@pytest.mark.parametrize(
    ("forwarded", "expected"),
    [
        (("203.0.113.9",), "203.0.113.9"),
        (("1.1.1.1, 203.0.113.9, 10.0.0.2",), "203.0.113.9"),
        (("10.0.0.2",), "10.0.0.2"),
        (("not-an-ip",), "unknown"),
        ((), "unknown"),
    ],
)
def test_client_ip_trusts_a_unix_socket_proxy_when_configured(forwarded, expected):
    request = request_from(None, *forwarded)
    assert client_ip(request, PROXIES, trust_unix=True) == expected


def test_trusted_proxies_setting_is_validated():
    settings = Settings(
        _env_file=None, trusted_proxies=["10.1.2.3/8", " 192.0.2.1 ", "UNIX"]
    )
    assert settings.trusted_proxies == ["10.0.0.0/8", "192.0.2.1/32", "unix"]
    assert settings.trusted_proxy_networks == PROXIES
    assert settings.trust_unix_proxy
    assert not Settings(_env_file=None).trust_unix_proxy
    with pytest.raises(ValueError):
        Settings(_env_file=None, trusted_proxies=["proxy.example"])

import re
from datetime import timedelta
from email import policy
from email.parser import BytesParser

from conftest import PASSWORD
from sqlalchemy import select
from test_workflow import campus as campus
from test_workflow import login

from app.accounts import router as auth
from app.accounts.mail import decrypt_payload
from app.accounts.roster_models import StudentEnrollment
from app.core.security import token_hash
from app.db.models import Account, ResetToken
from app.db.utc import utc_now
from app.jobs.io_worker import process_once
from app.jobs.models import MailOutbox


def register(client, email="manearakelyantt319@polytechnic.am", **extra):
    auth.get_settings().university_email_domains = ["polytechnic.am", "example.invalid"]
    return client.post(
        "/api/auth/register",
        json={"email": email, "display_name": "Mane Arakelyan", **extra},
    )


def raw_token(database):
    outbox = database.scalar(select(MailOutbox).order_by(MailOutbox.id.desc()))
    return decrypt_payload(outbox, auth.get_settings())["token"]


def test_registration_verification_and_forgot_password(client, database, tmp_path):
    email = "manearakelyantt319@polytechnic.am"
    response = register(client)
    assert response.status_code == 202
    account = database.scalar(select(Account).where(Account.email == email))
    assert account.role == "student" and not account.email_verified
    assert account.course_group_id is None
    assert (
        client.post(
            "/api/auth/login", json={"email": email, "password": PASSWORD}
        ).status_code
        == 401
    )
    assert (
        client.post("/api/auth/forgot-password", json={"email": email}).status_code
        == 202
    )
    assert len(list(database.scalars(select(MailOutbox)))) == 1
    process_once(database.get_bind(), "registration-test-io")
    message = BytesParser(policy=policy.default).parsebytes(
        next(tmp_path.glob("*.eml")).read_bytes()
    )
    assert message["To"] == email
    assert "verify" in message["Subject"]
    raw = re.search(r"#verify=([A-Za-z0-9_-]+)", message.get_content())[1]
    token = database.scalar(select(ResetToken))
    assert token.token == token_hash(raw) and token.purpose == "verify"
    assert not database.get(
        Account, account.id
    ).email_verified  # opening a link cannot mutate state
    body = {"token": raw, "password": PASSWORD}
    assert client.post("/api/auth/reset-password", json=body).status_code == 400
    assert client.post("/api/auth/verify-email", json=body).status_code == 204
    assert client.post("/api/auth/verify-email", json=body).status_code == 400
    login = client.post(
        "/api/auth/login", json={"email": email.upper(), "password": PASSWORD}
    )
    assert login.status_code == 200 and login.json()["user"]["role"] == "student"
    assert (
        client.post("/api/auth/forgot-password", json={"email": email}).status_code
        == 202
    )
    reset_messages = [
        BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        for path in tmp_path.glob("*.eml")
        if "token=" in path.read_text()
    ]
    reset = re.search(
        r"token=([A-Za-z0-9_-]+)",
        reset_messages[-1].get_body(preferencelist=("plain",)).get_content(),
    )[1]
    assert (
        client.post(
            "/api/auth/verify-email", json={"token": reset, "password": PASSWORD}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/auth/reset-password",
            json={"token": reset, "password": "Different-password-2026!"},
        ).status_code
        == 204
    )
    assert client.get("/api/auth/me").status_code == 401
    assert (
        client.post(
            "/api/auth/login", json={"email": email, "password": PASSWORD}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/auth/login",
            json={"email": email, "password": "Different-password-2026!"},
        ).status_code
        == 200
    )


def test_existing_account_is_not_overwritten(client, database):
    original = database.get(Account, 1).password_hash
    response = register(client, "admin@example.invalid", role="admin", is_active=True)
    assert response.status_code == 202
    assert response.json() == register(client).json()
    assert database.get(Account, 1).password_hash == original
    assert database.get(Account, 1).role == "admin"
    assert len(list(database.scalars(select(MailOutbox)))) == 1


def test_resend_does_not_grant_privileges_and_old_links_are_consumed(client, database):
    assert register(client, role="admin").status_code == 202
    first = raw_token(database)
    assert register(client).status_code == 202
    second = raw_token(database)
    assert first != second
    assert (
        client.post(
            "/api/auth/verify-email", json={"token": second, "password": PASSWORD}
        ).status_code
        == 204
    )
    assert (
        client.post(
            "/api/auth/verify-email", json={"token": first, "password": PASSWORD}
        ).status_code
        == 400
    )
    account = database.scalar(select(Account).where(Account.email.like("mane%")))
    assert account.role == "student" and account.course_group_id is None


def test_expired_disabled_and_short_password_verification(client, database):
    register(client)
    raw = raw_token(database)
    body = {"token": raw, "password": PASSWORD}
    assert (
        client.post(
            "/api/auth/verify-email", json={**body, "password": "short"}
        ).status_code
        == 422
    )
    token = database.scalar(select(ResetToken))
    account = database.get(Account, token.user_id)
    account.is_active = False
    database.commit()
    assert client.post("/api/auth/verify-email", json=body).status_code == 400
    account.is_active = True
    token.expires_at = utc_now() - timedelta(seconds=1)
    database.commit()
    assert client.post("/api/auth/verify-email", json=body).status_code == 400
    assert not account.email_verified


def test_registration_domain_validation_origin_throttle_and_configuration(
    client, database
):
    assert register(client, "student@gmail.com").status_code == 400
    assert register(client, "student@polytechnic.am.evil.com").status_code == 400
    assert register(client, "@polytechnic.am").status_code == 422
    assert register(client, display_name="   ").status_code == 422
    response = client.post(
        "/api/auth/register",
        headers={"origin": "https://evil.invalid"},
        json={"email": "a@polytechnic.am", "display_name": "Test"},
    )
    assert response.status_code == 403
    auth.get_settings().mail_mode = "disabled"
    assert register(client).status_code == 503
    auth.get_settings().mail_mode = "file"
    for _ in range(4):
        assert register(client).status_code == 202
    assert register(client).status_code == 429


def test_registration_assigns_selected_group_and_preserves_existing_account(client, database):
    from app.db.models import CourseGroup, Faculty, Major

    faculty = Faculty(name="Test faculty", code="TEST")
    database.add(faculty)
    database.flush()
    major = Major(faculty_id=faculty.id, name="Test major", major_code=123,
                  study_form="full", duration_yrs=4)
    database.add(major)
    database.flush()
    group = CourseGroup(major_id=major.id, admission_year=2026,
                        group_code="TEST-26", capacity=40)
    database.add(group)
    database.commit()
    assert client.get("/api/auth/registration-groups").json() == [
        {"id": group.id, "group_code": "TEST-26"}]
    assert register(client, course_group_id=group.id + 100).status_code == 422
    assert register(client, course_group_id=group.id).status_code == 202
    account = database.scalar(select(Account).where(Account.email.like("mane%")))
    assert account.course_group_id == group.id and account.role == "student"
    assert register(client, course_group_id=group.id + 100).status_code == 202
    assert account.course_group_id == group.id
    assert client.post("/api/auth/verify-email", json={
        "token": raw_token(database), "password": PASSWORD}).status_code == 204
    assert client.post("/api/auth/login", json={
        "email": account.email, "password": PASSWORD}).status_code == 200
    assert client.get("/api/auth/me").json()["user"]["course_group_id"] == group.id


def test_strict_registration_does_not_grant_requested_memberships(client, database):
    from app.db.models import CourseGroup, Faculty, Major

    config = client.get("/api/auth/registration-config")
    assert config.json() == {"strict_student_groups": False}
    assert config.headers["cache-control"] == "no-store"
    auth.get_settings().strict_student_groups = True
    assert client.get("/api/auth/registration-config").json() == {"strict_student_groups": True}

    faculty = Faculty(name="Roster faculty", code="ROSTER")
    database.add(faculty)
    database.flush()
    major = Major(faculty_id=faculty.id, name="Roster major", major_code=456,
                  study_form="full", duration_yrs=4)
    database.add(major)
    database.flush()
    group = CourseGroup(major_id=major.id, admission_year=2026,
                        group_code="ROSTER-26", capacity=40)
    database.add(group)
    database.commit()

    email = "ani@example.invalid"
    body = {"email": email, "course_group_id": group.id, "small_group_id": 999}
    response = client.post("/api/auth/register", json=body)
    assert response.status_code == 422
    assert response.json()["detail"] == "student_name_required"
    body.update(surname="  Սարգսյան  ", given_name="Անի")
    response = client.post("/api/auth/register", json=body)
    assert response.status_code == 202, response.text
    account = database.scalar(select(Account).where(Account.email == email))
    assert account.display_name == "Սարգսյան Անի"
    assert account.course_group_id is None and account.small_group_id is None

    assert client.post("/api/auth/verify-email", json={
        "token": raw_token(database), "password": PASSWORD}).status_code == 204
    assert client.post("/api/auth/login", json={
        "email": email, "password": PASSWORD}).status_code == 200
    assert client.get("/api/auth/me").json()["user"]["course_group_id"] is None


def test_strict_registration_assigns_matching_roster_only_after_verification(client, campus):
    auth.get_settings().strict_student_groups = True
    term, group, small = (campus[key] for key in ("term", "group", "small"))
    email = "armen@example.invalid"
    login(client, "admin@example.invalid")
    imported = client.post("/api/student-roster/import", json={
        "term_id": term.id,
        "csv": "group_code,surname,given_name,email\n"
        f"{group.group_code},Семёнов,Армен,{email}\n",
    })
    assert imported.status_code == 200 and imported.json()["imported"] == 1, imported.text

    response = client.post("/api/auth/register", json={
        "email": email, "course_group_id": group.id, "surname": "   СЕМЕНОВ  ",
        "given_name": "армен", "patronymic": "Гагикович",
    })
    assert response.status_code == 202, response.text
    db = campus["db"]
    student = db.scalar(select(Account).where(Account.email == email))
    assert student.course_group_id is None and student.small_group_id is None
    assert client.post("/api/auth/verify-email", json={
        "token": raw_token(db), "password": PASSWORD,
    }).status_code == 204
    login(client, email)
    profile = client.get("/api/auth/me").json()["user"]
    assert profile["course_group_id"] == group.id
    assert profile["small_group_id"] == small.id


def test_web_roster_switch_drives_registration_and_moves_waiting_students(client, campus):
    db, group = campus["db"], campus["group"]
    assert auth.get_settings().strict_student_groups is False

    def switch(enabled):
        login(client, "admin@example.invalid")
        response = client.put("/api/student-roster/mode", json={"enabled": enabled})
        assert response.status_code == 200, response.text

    def sign_up(email, **fields):
        return client.post("/api/auth/register", json={"email": email, **fields})

    def verify():
        response = client.post("/api/auth/verify-email", json={
            "token": raw_token(db), "password": PASSWORD,
        })
        assert response.status_code == 204, response.text

    def account(email):
        db.expire_all()
        return db.scalar(select(Account).where(Account.email == email))

    # On from the web: registration needs full names and waits for a roster check.
    switch(True)
    refused = sign_up("ani@example.invalid", display_name="Ani", course_group_id=group.id)
    assert refused.status_code == 422
    assert refused.json()["detail"] == "student_name_required"
    assert sign_up("ani@example.invalid", course_group_id=group.id,
                   surname="Սարգսյան", given_name="Անի").status_code == 202
    verify()
    waiting = account("ani@example.invalid")
    assert waiting.course_group_id is None
    assert db.get(StudentEnrollment, waiting.id).confirmed is False

    # Off: the waiting student takes the intake given at registration.
    switch(False)
    assert account("ani@example.invalid").course_group_id == group.id
    assert sign_up("open@example.invalid", display_name="Open Student",
                   course_group_id=group.id).status_code == 202
    verify()
    opened = account("open@example.invalid")
    assert opened.course_group_id == group.id
    assert db.get(StudentEnrollment, opened.id) is None

    # On again: open-mode students, old and new, wait in the queue for staff.
    switch(True)
    queue = client.get("/api/student-roster/requests").json()["enrollments"]
    assert {row["email"] for row in queue} == {
        "ani@example.invalid", "open@example.invalid", campus["student"].email,
    }

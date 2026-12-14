"""Local maintenance commands. Run from backend after applying migrations."""

import argparse
import json
from getpass import getpass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.accounts.roles import ADMIN
from app.accounts.router import EmailInput
from app.core.security import password_hash
from app.db.models import Account
from app.db.session import get_engine, lock_revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "seed-demo",
        help="Populate isolated development DB; write random credentials to ignored local file",
    )
    commands.add_parser(
        "seed-demo-deans",
        help="Add missing demo deans to existing demo groups; preserve all existing passwords and schedules",
    )
    synthetic = commands.add_parser(
        "seed-demo-synthetic",
        help="Install the Armenian synthetic timetable dataset in the development DB",
    )
    synthetic.add_argument(
        "--inputs-only",
        action="store_true",
        help="Load demo catalogs and workloads without publishing the bundled timetable",
    )
    synthetic.add_argument(
        "--copies", type=int, default=1, metavar="N",
        help="Install N independent copies of the campus (separate faculties, rooms and "
             "lecturers) to plan a larger university; copies 2..N have no published timetable",
    )
    synthetic.add_argument(
        "--copy-students", action="store_true",
        help="Also create the copies' student accounts (slow: every password is hashed)",
    )
    commands.add_parser(
        "replace-demo-with-itte",
        help="Replace the development DB's demo cohorts, timetables, students and rooms "
        "with the ITTE groups and students, and move the synthetic lessons onto them",
    )
    admin = commands.add_parser(
        "create-admin",
        help="Create a local administrator without changing existing accounts",
    )
    admin.add_argument("email")
    admin.add_argument("--name", required=True)
    args = parser.parse_args()
    if args.command in {"seed-demo", "seed-demo-deans"}:
        from app.demo import seed_demo, seed_demo_deans

        print(
            json.dumps(
                (seed_demo_deans if args.command == "seed-demo-deans" else seed_demo)(
                    Path(__file__).resolve().parents[1] / ".demo-credentials.json"
                )
            )
        )
    elif args.command == "seed-demo-synthetic":
        from app.demo_synthetic import seed_synthetic_demo

        credentials = Path(__file__).resolve().parents[1] / ".synthetic-demo-credentials.json"
        if args.copies < 1:
            parser.error("--copies must be at least 1")
        print(json.dumps(seed_synthetic_demo(
            credentials, inputs_only=args.inputs_only, copies=args.copies,
            students=args.copy_students,
        )))
    elif args.command == "replace-demo-with-itte":
        from app.itte_demo import seed_itte_demo

        root = Path(__file__).resolve().parents[1]
        print(json.dumps(seed_itte_demo(
            root / ".demo-credentials.json",
            root / ".synthetic-demo-credentials.json",
            root / ".itte-credentials.json",
        ), ensure_ascii=False))
    else:
        email = EmailInput(email=args.email).email
        password = getpass("Password (12+ characters): ")
        if not 12 <= len(password) <= 256 or getpass("Repeat password: ") != password:
            parser.error("Invalid password length or confirmation")
        with Session(get_engine()) as db:
            lock_revision(db)
            if db.scalar(select(Account.id).where(Account.email == email)):
                parser.error(
                    "Account exists; use the authenticated administrator interface"
                )
            db.add(
                Account(
                    email=email,
                    display_name=args.name,
                    role=ADMIN,
                    password_hash=password_hash(password),
                    must_change_password=True,
                )
            )
            db.commit()
        print("Administrator created; password change required at first login")


if __name__ == "__main__":
    main()

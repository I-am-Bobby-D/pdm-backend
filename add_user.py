import argparse
import os

from sqlalchemy import update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from models import User


def main():
    parser = argparse.ArgumentParser(description="Register or update a PDM user or manage their administrator access.")
    parser.add_argument("login", nargs="?")
    parser.add_argument("name", nargs="?")
    parser.add_argument("role", nargs="?", metavar="{viewer,engineer,lead}")
    operations = parser.add_mutually_exclusive_group()
    operations.add_argument("--grant-admin", metavar="LOGIN")
    operations.add_argument("--revoke-admin", metavar="LOGIN")
    args = parser.parse_args()

    grant = args.grant_admin is not None
    admin_login = args.grant_admin if grant else args.revoke_admin
    details = (args.login, args.name, args.role)
    if admin_login is not None:
        if any(value is not None for value in details):
            parser.error("Administrator options cannot be combined with positional user details.")
        if not os.environ.get("DB_URL", "").strip():
            parser.error("Set DB_URL explicitly before changing administrator access.")
    elif any(value is None for value in details):
        parser.error("Provide a login, name and role to register or update a user.")

    from db import engine

    try:
        with Session(engine) as session:
            if admin_login is not None:
                result = session.exec(update(User).where(User.login == admin_login).values(is_admin=grant))
                if result.rowcount == 0:
                    parser.error(f"Unknown login {admin_login!r}.")
                message = f"{'Granted' if grant else 'Revoked'} administrator access for {admin_login}"
            else:
                user_fields = {"name": args.name, "role": args.role}
                statement = insert(User).values(login=args.login, **user_fields)
                session.exec(statement.on_conflict_do_update(index_elements=[User.login], set_=user_fields))
                message = f"Saved {args.login} as {args.role}"
            session.commit()
    except SQLAlchemyError as exc:
        parser.exit(1, f"Could not update user: {getattr(exc, 'orig', exc)}\n")
    print(message)


if __name__ == "__main__":
    main()

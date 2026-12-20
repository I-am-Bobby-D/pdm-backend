"""Create PDM organization records on the server."""

import argparse
import os
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from organization import (
    InvalidOrganizationInput,
    category_code,
    create_category,
    create_project,
    create_subassembly,
    display_name,
    project_code,
    subassembly_name,
)


def argument_type(validate):
    def parse(value):
        try:
            return validate(value)
        except InvalidOrganizationInput as exc:
            raise argparse.ArgumentTypeError(str(exc)) from exc

    return parse


def add_record(session, args):
    if args.command == "project":
        create_project(session, args.code, args.name)
    elif args.command == "category":
        create_category(session, args.code, args.name)
    else:
        create_subassembly(session, args.project_code, args.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    project = commands.add_parser("project", help="Create a project")
    project.add_argument("code", type=argument_type(project_code))
    project.add_argument("name", type=argument_type(display_name))
    category = commands.add_parser("category", help="Create a category")
    category.add_argument("code", type=argument_type(category_code))
    category.add_argument("name", type=argument_type(display_name))
    subassembly = commands.add_parser("subassembly", help="Create a subassembly in an existing project")
    subassembly.add_argument("project_code", type=argument_type(display_name))
    subassembly.add_argument("name", type=argument_type(subassembly_name))
    args = parser.parse_args()

    db_url = os.environ.get("DB_URL")
    if not db_url:
        parser.error("Set DB_URL explicitly to the migrated SQLite database.")
    try:
        url = make_url(db_url)
        if url.get_backend_name() != "sqlite" or not url.database or not Path(url.database).is_file():
            parser.error("DB_URL must identify an existing SQLite database file.")
        from db import engine

        with Session(engine) as session:
            # Serialize duplicate checks with the insert, including concurrent CLI runs.
            session.execute(text("BEGIN IMMEDIATE"))
            add_record(session, args)
            session.commit()
    except ValueError as exc:
        parser.error(str(exc))
    except SQLAlchemyError as exc:
        parser.exit(1, f"Could not provision {args.command}: {getattr(exc, 'orig', exc)}\n")
    print(f"Created {args.command} {args.name!r}.")


if __name__ == "__main__":
    main()

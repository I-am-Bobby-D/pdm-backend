"""Create PDM organization records on the server."""

import argparse
import os
import re
from pathlib import Path
from unicodedata import category as unicode_category

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from models import Category, Project, Subassembly
from naming import slug


def display_name(value):
    if not value or value != value.strip() or any(
        unicode_category(char).startswith("C") for char in value
    ):
        raise argparse.ArgumentTypeError("Use a nonempty name without surrounding whitespace or control characters.")
    return value


def folder_component(value):
    # Windows clients use these components when creating local CAD folders.
    if not value or re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", value, re.IGNORECASE):
        raise argparse.ArgumentTypeError("The value must produce a usable folder name.")
    return value


def project_code(value):
    if not re.fullmatch(r"[A-Z0-9]+(?:-[A-Z0-9]+)*", value):
        raise argparse.ArgumentTypeError("Use uppercase ASCII letters and digits, with optional internal hyphens.")
    return folder_component(value)


def category_code(value):
    if not re.fullmatch(r"[A-Z0-9]+", value):
        raise argparse.ArgumentTypeError("Use uppercase ASCII letters and digits.")
    return value


def subassembly_name(value):
    value = display_name(value)
    if any(char in value for char in '<>:"/\\|?*') or value.endswith("."):
        raise argparse.ArgumentTypeError("Use a name without path separators, forbidden filename characters or a trailing dot.")
    folder_component(slug(value))
    return value


def add_record(session, args):
    if args.command == "project":
        if session.exec(select(Project.code).where(
            Project.code.collate("NOCASE") == args.code
        )).first() is not None:
            raise ValueError(f"Project {args.code!r} already exists.")
        session.add(Project(code=args.code, name=args.name))
    elif args.command == "category":
        if session.get(Category, args.code) is not None:
            raise ValueError(f"Category {args.code!r} already exists.")
        session.add(Category(code=args.code, name=args.name))
    else:
        if session.get(Project, args.project_code) is None:
            raise ValueError(f"Unknown project {args.project_code!r}.")
        if session.get(Subassembly, (args.project_code, args.name)) is not None:
            raise ValueError(f"Subassembly {args.name!r} already exists in {args.project_code!r}.")
        folder_slug = slug(args.name)
        conflict = session.exec(select(Subassembly.name).where(
            Subassembly.project_code == args.project_code,
            Subassembly.folder_slug == folder_slug,
        )).first()
        if conflict is not None:
            raise ValueError(f"Folder slug {folder_slug!r} collides with subassembly {conflict!r}.")
        session.add(Subassembly(project_code=args.project_code, name=args.name, folder_slug=folder_slug))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    project = commands.add_parser("project", help="Create a project")
    project.add_argument("code", type=project_code)
    project.add_argument("name", type=display_name)
    category = commands.add_parser("category", help="Create a category")
    category.add_argument("code", type=category_code)
    category.add_argument("name", type=display_name)
    subassembly = commands.add_parser("subassembly", help="Create a subassembly in an existing project")
    subassembly.add_argument("project_code", type=display_name)
    subassembly.add_argument("name", type=subassembly_name)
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

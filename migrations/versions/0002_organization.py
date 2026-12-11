"""Normalize projects, subassemblies, categories, and assigned filenames."""

import re

from alembic import context, op
import sqlalchemy as sa


revision = "0002_organization"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

CATEGORIES = {
    "MEC": "Mechanical",
    "ASM": "Assembly",
    "ELE": "Electrical",
    "PUR": "Purchased",
}
GB4_SUBASSEMBLIES = ("Pan base", "Tilt mechanism", "Laser mount")
SQLITE_MAX_INTEGER = 2**63 - 1


def legacy_slug(value):
    return re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-")


def check_database(connection):
    integrity = connection.exec_driver_sql("PRAGMA integrity_check").scalars().all()
    if integrity != ["ok"]:
        raise RuntimeError(f"SQLite integrity_check failed: {integrity!r}")
    violations = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
    if violations:
        raise RuntimeError(
            "SQLite foreign_key_check failed (table, rowid, parent, FK index): "
            f"{violations!r}"
        )


def read_legacy_data(connection):
    projects = {"GB4": "GB4"}
    folders = {("GB4", name): legacy_slug(name) for name in GB4_SUBASSEMBLIES}
    problems = []
    parts = []
    minimum_counters = {}

    rows = connection.execute(
        sa.text("SELECT number, project, subassembly, description FROM part ORDER BY number")
    )
    for number, project, subassembly, description in rows:
        if not all(isinstance(value, str) for value in (number, project, subassembly, description)):
            problems.append(f"{number!r}: expected text in legacy naming fields")
            continue
        if not project or project in (".", "..") or any(c in project for c in ("/", "\\", "\0")):
            problems.append(f"{number!r}: invalid project path component {project!r}")
        projects.setdefault(project, project)
        folders.setdefault((project, subassembly), legacy_slug(subassembly))

        prefix, _, digits = number.rpartition("-")
        project_prefix = f"{project}-"
        category = prefix.removeprefix(project_prefix)
        if (not prefix.startswith(project_prefix) or category not in CATEGORIES
                or not re.fullmatch(r"[0-9]{4,19}", digits)):
            problems.append(f"{number!r}: cannot parse number for stored project {project!r}")
            continue
        serial = int(digits)
        if not 1 <= serial < SQLITE_MAX_INTEGER or digits != f"{serial:04d}":
            problems.append(f"{number!r}: invalid or noncanonical serial")
            continue
        parts.append({"number": number, "category": category,
                      "file_stem": f"{number}_{legacy_slug(description)}"})
        minimum_counters[prefix] = max(minimum_counters.get(prefix, 1), serial + 1)

    seen_folders = {}
    for (project, name), slug in folders.items():
        if not slug:
            problems.append(f"{project!r}/{name!r}: empty legacy folder slug")
        key = (project, slug.lower())
        if key in seen_folders:
            problems.append(
                f"{project!r}: {seen_folders[key]!r} and {name!r} "
                f"have colliding folder slugs ({slug!r}, case-insensitive)"
            )
        seen_folders[key] = name

    for prefix, value in connection.execute(sa.text("SELECT prefix, next_value FROM counter")):
        if not isinstance(value, int) or value < 1:
            problems.append(f"counter {prefix!r}: invalid next_value {value!r}")

    if problems:
        raise RuntimeError("Organization migration preflight failed:\n" + "\n".join(problems))
    return projects, folders, parts, minimum_counters


def migration_connection():
    if context.is_offline_mode():
        raise RuntimeError("Organization migration requires an online SQLite database.")
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        raise RuntimeError("Organization migration requires SQLite.")
    if connection.exec_driver_sql("PRAGMA foreign_keys").scalar():
        raise RuntimeError("Organization migration requires the Alembic batch connection.")
    check_database(connection)
    return connection


def upgrade():
    connection = migration_connection()
    projects, folders, parts, minimum_counters = read_legacy_data(connection)

    project = op.create_table(
        "project",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
    )
    category = op.create_table(
        "category",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
    )
    subassembly = op.create_table(
        "subassembly",
        sa.Column("project_code", sa.String(), sa.ForeignKey("project.code"), primary_key=True),
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("folder_slug", sa.String(collation="NOCASE"), nullable=False),
        sa.UniqueConstraint("project_code", "folder_slug", name="uq_subassembly_project_folder"),
        sa.CheckConstraint("folder_slug <> '' AND folder_slug NOT GLOB '*[^A-Za-z0-9-]*'",
                           name="ck_subassembly_folder_slug"),
    )
    op.bulk_insert(project, [{"code": code, "name": name} for code, name in projects.items()])
    op.bulk_insert(category, [{"code": code, "name": name} for code, name in CATEGORIES.items()])
    op.bulk_insert(subassembly, [
        {"project_code": code, "name": name, "folder_slug": slug}
        for (code, name), slug in folders.items()
    ])

    op.add_column("part", sa.Column("category", sa.String()))
    op.add_column("part", sa.Column("file_stem", sa.String()))
    if parts:
        connection.execute(sa.text(
            "UPDATE part SET category = :category, file_stem = :file_stem WHERE number = :number"
        ), parts)
    if minimum_counters:
        connection.execute(sa.text(
            "INSERT INTO counter (prefix, next_value) VALUES (:prefix, :minimum) "
            "ON CONFLICT(prefix) DO UPDATE SET next_value = "
            "max(counter.next_value, excluded.next_value)"
        ), [{"prefix": prefix, "minimum": minimum} for prefix, minimum in minimum_counters.items()])

    with op.batch_alter_table("part", recreate="always") as batch:
        batch.alter_column("category", existing_type=sa.String(), nullable=False)
        batch.alter_column("file_stem", existing_type=sa.String(), nullable=False)
        batch.create_foreign_key("fk_part_category", "category", ["category"], ["code"])
        batch.create_foreign_key(
            "fk_part_subassembly", "subassembly",
            ["project", "subassembly"], ["project_code", "name"],
        )

    for table, columns in (
        ("project", ("code",)),
        ("category", ("code",)),
        ("subassembly", ("folder_slug",)),
        ("part", ("number", "file_stem")),
    ):
        changed = " OR ".join(f"NEW.{column} COLLATE BINARY IS NOT OLD.{column}" for column in columns)
        op.execute(
            f"CREATE TRIGGER immutable_{table}_identifiers "
            f"BEFORE UPDATE OF {', '.join(columns)} ON {table} "
            f"WHEN {changed} "
            f"BEGIN SELECT RAISE(ABORT, 'Assigned {table} identifiers are immutable'); END"
        )
    check_database(connection)


def downgrade():
    connection = migration_connection()
    for table in ("project", "category", "subassembly", "part"):
        op.execute(f"DROP TRIGGER immutable_{table}_identifiers")
    with op.batch_alter_table("part", recreate="always") as batch:
        batch.drop_constraint("fk_part_subassembly", type_="foreignkey")
        batch.drop_constraint("fk_part_category", type_="foreignkey")
        batch.drop_column("file_stem")
        batch.drop_column("category")
    op.drop_table("subassembly")
    op.drop_table("category")
    op.drop_table("project")
    check_database(connection)

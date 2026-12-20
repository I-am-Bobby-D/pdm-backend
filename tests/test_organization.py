import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, create_engine, select


@pytest.fixture
def organization_engine(client, migrated_db):
    _, env = migrated_db
    engine = create_engine(env["DB_URL"])
    try:
        yield engine
    finally:
        engine.dispose()


def test_shared_organization_validators_reject_unsafe_values(client):
    from organization import (
        InvalidOrganizationInput, category_code, display_name, project_code, subassembly_name,
    )

    for validator, value, message in (
        (project_code, "LAB-É", "uppercase ASCII"),
        (project_code, "COM1", "usable folder name"),
        (category_code, "bad", "uppercase ASCII"),
        (display_name, " Padded", "surrounding whitespace"),
        (display_name, "Line\nfeed", "control characters"),
        (subassembly_name, "Sensor/ mounts", "path separators"),
        (subassembly_name, "Sensor.", "trailing dot"),
        (subassembly_name, "!!!", "usable folder name"),
        (subassembly_name, "NUL!", "usable folder name"),
    ):
        with pytest.raises(InvalidOrganizationInput, match=message):
            validator(value)
    assert project_code("LAB-7") == "LAB-7"
    assert category_code("FIX") == "FIX"
    assert display_name("Étage 2") == "Étage 2"
    assert subassembly_name("Sensor mounts") == "Sensor mounts"


def test_shared_organization_inserts_enforce_conflict_scope(organization_engine):
    from models import Project, Subassembly
    from organization import (
        OrganizationConflict, UnknownProject, create_category, create_project, create_subassembly,
    )

    with Session(organization_engine) as session, session.begin():
        session.add(Project(code="Legacy_1", name="Existing project"))
        first = create_project(session, "LAB-7", "Test stand")
        second = create_project(session, "LAB-8", "Second test stand")
        category = create_category(session, "FIX", "Fixtures")
        assert (first.code, second.code, category.code) == ("LAB-7", "LAB-8", "FIX")
        for project in (first.code, second.code, "Legacy_1"):
            assert create_subassembly(session, project, "Sensor mounts").folder_slug == "Sensor-mounts"

        with pytest.raises(OrganizationConflict, match="already exists"):
            create_project(session, "LAB-7", "Duplicate project")
        with pytest.raises(OrganizationConflict, match="already exists"):
            create_category(session, "FIX", "Duplicate category")
        with pytest.raises(OrganizationConflict, match="already exists"):
            create_subassembly(session, first.code, "Sensor mounts")
        with pytest.raises(OrganizationConflict, match="collides with subassembly"):
            create_subassembly(session, first.code, "sensor-mounts")
        with pytest.raises(UnknownProject, match="Unknown project"):
            create_subassembly(session, "LAB-9", "Sensor mounts")

    with Session(organization_engine) as session:
        folders = session.exec(
            select(Subassembly.project_code, Subassembly.folder_slug)
            .where(Subassembly.folder_slug == "Sensor-mounts")
            .order_by(Subassembly.project_code)
        ).all()
        assert folders == [
            ("LAB-7", "Sensor-mounts"), ("LAB-8", "Sensor-mounts"), ("Legacy_1", "Sensor-mounts"),
        ]


def test_shared_inserts_roll_back_if_later_insert_fails(organization_engine):
    from models import Category, Project, Subassembly
    from organization import create_category, create_project, create_subassembly

    with organization_engine.begin() as connection:
        connection.exec_driver_sql("""
            CREATE TRIGGER reject_test_category BEFORE INSERT ON category
            WHEN NEW.code = 'BLOCKED'
            BEGIN SELECT RAISE(ABORT, 'test category failure'); END
        """)

    with pytest.raises(IntegrityError, match="test category failure"):
        with Session(organization_engine) as session, session.begin():
            create_project(session, "ROLLBACK", "Discarded project")
            create_subassembly(session, "ROLLBACK", "Discarded folder")
            session.flush()
            create_category(session, "BLOCKED", "Rejected category")

    with Session(organization_engine) as session:
        assert session.get(Project, "ROLLBACK") is None
        assert session.get(Subassembly, ("ROLLBACK", "Discarded folder")) is None
        assert session.get(Category, "BLOCKED") is None

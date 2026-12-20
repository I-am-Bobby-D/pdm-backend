"""Validate and stage organization records in the caller's session."""

import re
from unicodedata import category as unicode_category

from sqlmodel import Session, select

from models import Category, Project, Subassembly
from naming import slug


class InvalidOrganizationInput(ValueError):
    pass


class OrganizationConflict(ValueError):
    pass


class UnknownProject(ValueError):
    pass


def display_name(value: str) -> str:
    if not value or value != value.strip() or any(
        unicode_category(char).startswith("C") for char in value
    ):
        raise InvalidOrganizationInput(
            "Use a nonempty name without surrounding whitespace or control characters."
        )
    return value


def _folder_component(value: str) -> str:
    # Windows clients use these components when creating local CAD folders.
    if not value or re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", value, re.IGNORECASE):
        raise InvalidOrganizationInput("The value must produce a usable folder name.")
    return value


def project_code(value: str) -> str:
    if not re.fullmatch(r"[A-Z0-9]+(?:-[A-Z0-9]+)*", value):
        raise InvalidOrganizationInput(
            "Use uppercase ASCII letters and digits, with optional internal hyphens."
        )
    return _folder_component(value)


def category_code(value: str) -> str:
    if not re.fullmatch(r"[A-Z0-9]+", value):
        raise InvalidOrganizationInput("Use uppercase ASCII letters and digits.")
    return value


def subassembly_name(value: str) -> str:
    value = display_name(value)
    if any(char in value for char in '<>:"/\\|?*') or value.endswith("."):
        raise InvalidOrganizationInput(
            "Use a name without path separators, forbidden filename characters or a trailing dot."
        )
    _folder_component(slug(value))
    return value


def create_project(session: Session, code: str, name: str) -> Project:
    code = project_code(code)
    name = display_name(name)
    existing = session.exec(select(Project.code).where(Project.code.collate("NOCASE") == code)).first()
    if existing is not None:
        raise OrganizationConflict(f"Project {code!r} already exists.")
    project = Project(code=code, name=name)
    session.add(project)
    return project


def create_category(session: Session, code: str, name: str) -> Category:
    code = category_code(code)
    name = display_name(name)
    if session.get(Category, code) is not None:
        raise OrganizationConflict(f"Category {code!r} already exists.")
    category = Category(code=code, name=name)
    session.add(category)
    return category


def create_subassembly(session: Session, project_code: str, name: str) -> Subassembly:
    # Existing project codes may predate the provisioning format.
    project_code = display_name(project_code)
    name = subassembly_name(name)
    if session.get(Project, project_code) is None:
        raise UnknownProject(f"Unknown project {project_code!r}.")
    if session.get(Subassembly, (project_code, name)) is not None:
        raise OrganizationConflict(f"Subassembly {name!r} already exists in {project_code!r}.")
    folder_slug = slug(name)
    conflict = session.exec(select(Subassembly.name).where(
        Subassembly.project_code == project_code,
        Subassembly.folder_slug == folder_slug,
    )).first()
    if conflict is not None:
        raise OrganizationConflict(f"Folder slug {folder_slug!r} collides with subassembly {conflict!r}.")
    subassembly = Subassembly(project_code=project_code, name=name, folder_slug=folder_slug)
    session.add(subassembly)
    return subassembly

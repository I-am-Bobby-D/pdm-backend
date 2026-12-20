import json
import re
from contextlib import contextmanager
from sqlite3 import SQLITE_BUSY, SQLITE_CONSTRAINT_PRIMARYKEY, SQLITE_CONSTRAINT_UNIQUE, SQLITE_LOCKED
from typing import Annotated, Optional
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from pydantic import BeforeValidator, ConfigDict
from sqlalchemy import func, or_, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, SQLModel, select
from auth import current_user, require, require_admin
from db import get_session
from models import BomLink, Category, Counter, Lock, Part, Project, Subassembly, User, Version
from naming import slug
from organization import (
	InvalidOrganizationInput, OrganizationConflict, UnknownProject,
	create_category, create_project, create_subassembly,
)
from storage import path_for, store


app = FastAPI(title="PDM API")

EDITORS = ("engineer", "lead")
INTERNAL_PART_FIELDS = {"number", "file_stem"}
DESCRIPTION_SLUG_LIMIT = 60
MAX_VERSION = 9999

class NewPart(SQLModel):
	project: str
	category: str
	subassembly: str
	kind: str # "part" or "assembly"
	description: str

class OrganizationEntry(SQLModel):
	code: str
	name: str

class CategoryResponse(OrganizationEntry):
	pass

class NewOrganizationEntry(OrganizationEntry):
	model_config = ConfigDict(extra="forbid", strict=True)

class NewSubassembly(SQLModel):
	model_config = ConfigDict(extra="forbid", strict=True)
	name: str

class SubassemblyResponse(SQLModel):
	project_code: str
	name: str
	folder_slug: str

class PublicUser(SQLModel):
	login: str
	name: str
	role: str

def part_data(part: Part):
	return {"key": part.number, "name": part.file_stem.rsplit("_", 1)[-1],
		**part.model_dump(exclude=INTERNAL_PART_FIELDS)}

def version_file_name(part: Part, version: int):
	if part.file_stem != part.number:
		return part.file_stem
	# Preserve attachment names for records created with description-based keys.
	name = part.file_stem.rsplit("_", 1)[-1]
	return f"{part.project}-{part.category}-{version:04d}_{name}"

def latest_version(session: Session, part_number: str):
	return session.exec(select(func.max(Version.number))
		.where(Version.part_number == part_number)).one()

def required_part(key: str, session: Session = Depends(get_session)) -> Part:
	part = session.get(Part, key)
	if part is None:
		raise HTTPException(404, "Unknown part")
	return part

def parse_form_version(value: str) -> int:
	if not isinstance(value, str) or not re.fullmatch(r"[+-]?[0-9]+", value):
		raise ValueError("Input should be a valid integer")
	return int(value, 10)

async def read_expected_version(
	request: Request,
	version: Annotated[Optional[int], BeforeValidator(parse_form_version), Form()] = None,
) -> Optional[int]:
	# FastAPI treats an empty form field as missing, but only omission opts out of the version check.
	if (await request.form()).get("version") == "":
		raise RequestValidationError([{
			"type": "int_parsing", "loc": ("body", "version"),
			"msg": "Input should be a valid integer", "input": "",
		}])
	return version

async def read_children_field(request: Request, children: str = Form("[]")) -> str:
	# FastAPI otherwise treats an explicitly empty form field as missing.
	return "" if (await request.form()).get("children") == "" else children


@contextmanager
def lock_transaction(session: Session):
	# Reserve SQLite's writer slot before reading the current lock state.
	try:
		session.execute(text("BEGIN IMMEDIATE"))
		yield
		session.commit()
	except OperationalError as exc:
		# Extended SQLite result codes carry the primary code in the low byte.
		code = getattr(exc.orig, "sqlite_errorcode", 0)
		if (code & 0xff) in (SQLITE_BUSY, SQLITE_LOCKED):
			raise HTTPException(503, "Database is busy", headers={"Retry-After": "1"}) from exc
		raise
	finally:
		if session.in_transaction():
			session.rollback()


@contextmanager
def organization_transaction(session: Session, *unique_columns: str):
	try:
		with lock_transaction(session):
			yield
	except InvalidOrganizationInput as exc:
		raise HTTPException(422, str(exc)) from exc
	except UnknownProject as exc:
		raise HTTPException(404, str(exc)) from exc
	except OrganizationConflict as exc:
		raise HTTPException(409, str(exc)) from exc
	except IntegrityError as exc:
		code = getattr(exc.orig, "sqlite_errorcode", None)
		if code in (SQLITE_CONSTRAINT_PRIMARYKEY, SQLITE_CONSTRAINT_UNIQUE):
			columns = str(exc.orig).removeprefix("UNIQUE constraint failed: ")
			if columns in unique_columns:
				raise HTTPException(409, "Organization record already exists") from exc
		raise

@app.get("/health")
def health():
	return {"ok": True}

@app.get("/me", response_model=PublicUser)
def me(user: User = Depends(current_user)):
	return user

@app.get("/projects")
def projects(user: User = Depends(current_user), session: Session = Depends(get_session)):
	result = {}
	# Rowid preserves the seeded subassembly order in the legacy response.
	rows = select(Project.code, Subassembly.name).outerjoin(Subassembly).order_by(
		Project.code, text("subassembly.rowid"))
	for code, name in session.exec(rows):
		names = result.setdefault(code, [])
		if name is not None:
			names.append(name)
	return result

@app.get("/categories")
def categories(user: User = Depends(current_user),
	       session: Session = Depends(get_session)) -> list[CategoryResponse]:
	return [CategoryResponse(code=code, name=name)
		for code, name in session.exec(select(Category.code, Category.name).order_by(Category.code))]

@app.post("/projects", status_code=201, dependencies=[Depends(require_admin)])
def add_project(body: NewOrganizationEntry, session: Session = Depends(get_session)) -> OrganizationEntry:
	with organization_transaction(session, "project.code"):
		return OrganizationEntry.model_validate(create_project(session, body.code, body.name))

@app.post("/projects/{project_code}/subassemblies", status_code=201, dependencies=[Depends(require_admin)])
def add_subassembly(project_code: str, body: NewSubassembly,
		    session: Session = Depends(get_session)) -> SubassemblyResponse:
	with organization_transaction(session, "subassembly.project_code, subassembly.name",
				      "subassembly.project_code, subassembly.folder_slug"):
		return SubassemblyResponse.model_validate(create_subassembly(session, project_code, body.name))

@app.post("/categories", status_code=201, dependencies=[Depends(require_admin)])
def add_category(body: NewOrganizationEntry, session: Session = Depends(get_session)) -> CategoryResponse:
	with organization_transaction(session, "category.code"):
		return CategoryResponse.model_validate(create_category(session, body.code, body.name))

@app.post("/parts", status_code=201)
def create_part(body: NewPart,
		user: User = Depends(require(*EDITORS)),
		session: Session = Depends(get_session)):

	with lock_transaction(session):
		return insert_part(session, body, user.login)

def insert_part(session: Session, body: NewPart, login: str):
	if session.get(Project, body.project) is None:
		raise HTTPException(400, "Unknown project")
	subassembly = session.get(Subassembly, (body.project, body.subassembly))
	if subassembly is None:
		raise HTTPException(400, "Unknown subassembly")
	if session.get(Category, body.category) is None:
		raise HTTPException(400, "Unknown category")
	if body.kind not in ("part", "assembly"):
		raise HTTPException(400, "Unknown kind")
	if not body.description.strip():
		raise HTTPException(400, "Description is required")
	description_slug = slug(body.description)
	if not description_slug:
		raise HTTPException(400, "Description must produce a nonempty slug")
	if len(description_slug) > DESCRIPTION_SLUG_LIMIT:
		raise HTTPException(400, f"Description slug must be at most {DESCRIPTION_SLUG_LIMIT} characters")

	prefix = f"{body.project}-{body.category}"
	counter = session.get(Counter, prefix)
	if counter is None:
		counter = Counter(prefix=prefix)
		session.add(counter)
	key = f"{prefix}-{counter.next_value:04d}"
	counter.next_value += 1
	file_stem = f"{key}_{description_slug}"
	folder = f"{body.project}/{subassembly.folder_slug}"

	session.add(Part(number=key, project=body.project,
		subassembly=body.subassembly, category=body.category, file_stem=file_stem,
		kind=body.kind, description=body.description,
		created_by=login))
	session.flush() # Insert the part before its dependent checkout lock.

	# Creator holds until first check-in
	session.add(Lock(part_number=key, holder=login))
	return {"key": key, "folder": folder, "latest_version": None}

@app.get("/parts")
def search(q: str = "", project: Optional[str] = None,
	   user: User = Depends(current_user),
	   session: Session = Depends(get_session)):
	stmt = select(Part)
	if q:
		stmt = stmt.where(or_(Part.number.contains(q, autoescape=True),
			Part.description.contains(q, autoescape=True)))
	if project:
		stmt = stmt.where(Part.project == project)
	return [part_data(part) for part in session.exec(stmt.order_by(Part.number).limit(50))]

@app.get("/parts/{key}")
def get_part(key: str, user: User = Depends(current_user),
	     session: Session = Depends(get_session)):
	part = required_part(key, session)
	lock = session.get(Lock, key)

	return {"part": part_data(part), "locked_by": lock.holder if lock else None,
		"latest_version": latest_version(session, key)}

@app.post("/parts/{key}/checkout")
def checkout(key: str, user: User = Depends(require(*EDITORS)),
	      session: Session = Depends(get_session)):
	login = user.login
	with lock_transaction(session):
		required_part(key, session)
		lock = session.get(Lock, key)
		if lock is None:
			session.add(Lock(part_number=key, holder=login))
		elif lock.holder != login:
			raise HTTPException(409, f"Checked out by {lock.holder}")
	return {"locked_by": login}

def validate_children(session: Session, parent: str, parent_version: int, children: str) -> list[BomLink]:
	try:
		entries = json.loads(children)
	except json.JSONDecodeError:
		raise HTTPException(400, "children must be a JSON list of objects")
	if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
		raise HTTPException(400, "children must be a JSON list of objects")

	keys = set()
	for entry in entries:
		child, quantity = entry.get("child"), entry.get("quantity", 1)
		if not isinstance(child, str) or not child.strip():
			raise HTTPException(400, "Each child must name a part key")
		if child == parent:
			raise HTTPException(400, "An assembly cannot contain itself")
		if type(quantity) is not int or not 1 <= quantity <= 2**63 - 1:
			raise HTTPException(400, "Child quantity must be a positive integer that fits in 64 bits")
		if child in keys:
			raise HTTPException(400, f"Child {child} is listed twice.")
		keys.add(child)

	for entry in entries:
		child_key = entry["child"]
		if session.get(Part, child_key) is None:
			raise HTTPException(400, f"Child {child_key} is not a registered part.")

	links = []
	for position, entry in enumerate(entries):
		child_key, version = entry["child"], entry.get("version")
		if type(version) is not int:
			raise HTTPException(400, f"Child {child_key} version must be an integer.")
		if not 1 <= version <= MAX_VERSION or find_version(session, child_key, version) is None:
			raise HTTPException(400, f"Child {child_key} version {version:04d} does not exist.")
		links.append(BomLink(parent=parent, parent_version=parent_version, child=child_key,
			child_version=version, quantity=entry.get("quantity", 1), position=position))
	return links


@app.post("/parts/{key}/checkin")
def checkin(native: Annotated[UploadFile, File()],
	    step: Optional[UploadFile] = File(None),
	    comment: str = Form(""),
	    user: User = Depends(require(*EDITORS)),
	    part: Part = Depends(required_part),
	    children: str = Depends(read_children_field),
	    requested_version: Optional[int] = Depends(read_expected_version),
	    session: Session = Depends(get_session)):
	key = part.number
	with lock_transaction(session):
		lock = session.get(Lock, part.number)
		if not lock or lock.holder != user.login:
			raise HTTPException(409, "Check the part out before checking it in")
		version = (latest_version(session, part.number) or 0) + 1
		if requested_version is not None and requested_version != version:
			raise HTTPException(409, f"Version {version:04d} expected, got {requested_version:04d}")
		if version > MAX_VERSION:
			raise HTTPException(409, f"{key} already has version 9999, the highest.")
		links = validate_children(session, key, version, children)

		saved = Version(part_number=part.number, number=version, native_sha256=store(native),
			step_sha256=store(step) if step else None, comment=comment, author=user.login)
		session.add(saved)
		session.delete(lock)
		if part.kind == "assembly":
			session.flush()
			session.add_all(links)
		file_name = version_file_name(part, version)
	return {"version": version, "file_name": file_name}


@app.post("/parts/{key}/undo-checkout")
def undo_checkout(key: str, user: User = Depends(require(*EDITORS)),
		  session: Session = Depends(get_session)):
	login = user.login
	with lock_transaction(session):
		required_part(key, session)
		lock = session.get(Lock, key)
		if lock is not None:
			if lock.holder != login:
				raise HTTPException(403, f"Checked out by {lock.holder}")
			session.delete(lock)
	return {"locked_by": None}


@app.get("/parts/{key}/versions")
def versions(key: str, user: User = Depends(current_user),
	     session: Session = Depends(get_session)):
	versions = session.exec(select(Version).where(Version.part_number == key)
		.order_by(Version.number.desc()))
	return [{"part_key": key, **version.model_dump(exclude={"part_number"})} for version in versions]

def find_version(session: Session, part_number: str, version: int):
	if not 1 <= version <= 2**63 - 1:
		return None
	return session.exec(select(Version).where(Version.part_number == part_number,
		Version.number == version)).first()

@app.get("/parts/{key}/versions/{v}/children")
def version_children(key: str, v: int, user: User = Depends(current_user),
		session: Session = Depends(get_session)):
	if find_version(session, key, v) is None:
		raise HTTPException(404, "No such part or version")
	links = session.exec(select(BomLink).where(BomLink.parent == key, BomLink.parent_version == v)
		.order_by(BomLink.position))
	return [{"child": link.child, "version": link.child_version, "quantity": link.quantity} for link in links]

@app.get("/parts/{key}/versions/{v}/{which}")
def download(key: str, v: int, which: str, user: User = Depends(current_user),
	session: Session = Depends(get_session)):
	part = session.get(Part, key)
	ver = find_version(session, key, v)
	if not part or not ver:
		raise HTTPException(404, "No such part or version")
	if which == "native":
		digest, ext = ver.native_sha256, ".SLDASM" if part.kind == "assembly" else ".SLDPRT"
	elif which == "step" and ver.step_sha256:
		digest, ext = ver.step_sha256, ".step"
	else:
		raise HTTPException(404, "No such file")
	return FileResponse(path_for(digest),
		filename=f"{version_file_name(part, v)}{ext}")

@app.get("/parts/{key}/where-used")
def where_used(key: str, user: User = Depends(current_user),
	       session: Session = Depends(get_session)):
	latest = select(func.max(Version.number)).where(Version.part_number == BomLink.parent).scalar_subquery()
	links = session.exec(select(BomLink).where(BomLink.child == key, BomLink.parent_version == latest)
		.order_by(BomLink.parent))
	return [{"assembly": link.parent, "assembly_version": link.parent_version,
		"child_version": link.child_version, "quantity": link.quantity} for link in links]

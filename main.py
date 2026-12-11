import json
from contextlib import contextmanager
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED
from typing import Optional
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, or_, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, SQLModel, select
from auth import current_user, require
from db import get_session
from models import BomLink, Category, Lock, Part, Project, Subassembly, User, Version
from naming import slug
from storage import path_for, store


app = FastAPI(title="PDM API")

EDITORS = ("engineer", "lead")
INTERNAL_PART_FIELDS = {"category", "file_stem"}

class NewPart(SQLModel):
	project: str
	category: str
	subassembly: str
	kind: str # "part" or "assembly"
	description: str

class CategoryResponse(SQLModel):
	code: str
	name: str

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

@app.get("/health")
def health():
	return {"ok": True}

@app.get("/me")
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

@app.post("/parts", status_code=201)
def create_part(body: NewPart,
		user: User = Depends(require(*EDITORS)),
		session: Session = Depends(get_session)):

	if session.get(Project, body.project) is None:
		raise HTTPException(400, "Unknown project")
	subassembly = session.get(Subassembly, (body.project, body.subassembly))
	if subassembly is None:
		raise HTTPException(400, "Unknown subassembly")
	if session.get(Category, body.category) is None:
		raise HTTPException(400, "Unknown category")
	if body.kind not in ("part", "assembly"):
		raise HTTPException(400, "Unknown kind")

	prefix = f"{body.project}-{body.category}"
	#Atomic numbering: the UPDATE reserves the number in one step, so two
	# simultaneous requests can never receive the same value.
	session.execute(text("INSERT INTO counter (prefix, next_value) VALUES (:p, 1) "
		 "ON CONFLICT(prefix) DO NOTHING"), {"p": prefix})

	n = session.execute(text("UPDATE counter "
			       	 "SET next_value = next_value + 1 "
				 "WHERE prefix = :p "
				 "RETURNING next_value - 1"
				),
				{"p": prefix}
				).scalar_one()

	number = f"{prefix}-{n:04d}"
	file_stem = f"{number}_{slug(body.description)}"
	folder = f"{body.project}/{subassembly.folder_slug}"

	session.add(Part(number=number, project=body.project,
		subassembly=body.subassembly, category=body.category, file_stem=file_stem,
		kind=body.kind, description=body.description,
		created_by=user.login))
	session.flush() # Insert the part before its dependent checkout lock.

	# Creator holds until first check-in
	session.add(Lock(part_number=number, holder=user.login))
	session.commit()
	return {"number": number,
		"file_name": file_stem,
		"folder": folder}

@app.get("/parts")
def search(q: str = "", project: Optional[str] = None,
	   user: User = Depends(current_user),
	   session: Session = Depends(get_session)):
	stmt = select(Part)
	if q:
		stmt = stmt.where(or_(Part.number.contains(q),
			Part.description.contains(q)))
	if project:
		stmt = stmt.where(Part.project == project)
	return [part.model_dump(exclude=INTERNAL_PART_FIELDS)
		for part in session.exec(stmt.order_by(Part.number).limit(50))]

@app.get("/parts/{number}")
def get_part(number: str, user: User = Depends(current_user),
	     session: Session = Depends(get_session)):
	part = session.get(Part, number)
	if not part:
		raise HTTPException(404, "Unknown part")
	lock = session.get(Lock, number)
	latest = session.exec(select(func.max(Version.number))
		.where(Version.part_number == number)).one()

	return {"part": part.model_dump(exclude=INTERNAL_PART_FIELDS),
		"locked_by": lock.holder if lock else None, "latest_version": latest}

@app.post("/parts/{number}/checkout")
def checkout(number: str, user: User = Depends(require(*EDITORS)),
	      session: Session = Depends(get_session)):
	login = user.login
	with lock_transaction(session):
		if not session.get(Part, number):
			raise HTTPException(404, "Unknown part")
		lock = session.get(Lock, number)
		if lock is None:
			session.add(Lock(part_number=number, holder=login))
		elif lock.holder != login:
			raise HTTPException(409, f"Checked out by {lock.holder}")
	return {"locked_by": login}

@app.post("/parts/{number}/checkin")
def checkin(number: str,
	    native: UploadFile = File(...),
	    step: Optional[UploadFile] = File(None),
	    comment: str = Form(""),
	    children: str = Form("[]"), # assemblies: [{"child": "GB4-MEC-0042", "quantity": 2}]
	    user: User = Depends(require(*EDITORS)),
	    session: Session = Depends(get_session)):
	part = session.get(Part, number)
	lock = session.get(Lock, number)
	if not part:
		raise HTTPException(404, "Unknown part")
	if not lock or lock.holder != user.login:
		raise HTTPException(409, "Check the part out before checking it in")
	try:
		child_list = json.loads(children)
	except json.JSONDecodeError:
		raise HTTPException(400, "children must be a JSON list")

	native_hash = store(native)
	step_hash = store(step) if step else None
	last = session.exec(select(func.max(Version.number))
		.where(Version.part_number == number)).one() or 0
	version = Version(part_number=number, number=last + 1,
		native_sha256=native_hash,
		step_sha256=step_hash,
		comment=comment,
		author=user.login)
	session.add(version)

	if part.kind == "assembly": #replace ASM child list
		for old in session.exec(select(BomLink).where(BomLink.parent == number)).all():
			session.delete(old)
		for c in child_list:
			session.add(BomLink(parent=number, child=c["child"],
				quantity=c.get("quantity", 1)))
	session.delete(lock)
	try:
		session.commit() # version, BOM and unlock land together or not at all
	except IntegrityError:
		session.rollback()
		raise HTTPException(400, "An assembly child is not a registered part")
	return {"version": version.number}


@app.post("/parts/{number}/undo-checkout")
def undo_checkout(number: str, user: User = Depends(require(*EDITORS)),
		  session: Session = Depends(get_session)):
	login = user.login
	with lock_transaction(session):
		if not session.get(Part, number):
			raise HTTPException(404, "Unknown part")
		lock = session.get(Lock, number)
		if lock is not None:
			if lock.holder != login:
				raise HTTPException(403, f"Checked out by {lock.holder}")
			session.delete(lock)
	return {"locked_by": None}


@app.get("/parts/{number}/versions")
def versions(number: str, user: User = Depends(current_user),
	     session: Session = Depends(get_session)):
	return session.exec(select(Version).where(Version.part_number == number)
		.order_by(Version.number.desc())).all()

@app.get("/parts/{number}/versions/{v}/{which}")
def download(number: str, v: int, which: str, user: User = Depends(current_user),
	session: Session = Depends(get_session)):
	part = session.get(Part, number)
	ver = session.exec(select(Version).where(Version.part_number == number,
		Version.number == v)).first()
	if not part or not ver:
		raise HTTPException(404, "No such part or version")
	if which == "native":
		digest, ext = ver.native_sha256, ".SLDASM" if part.kind == "assembly" else ".SLDPRT"
	elif which == "step" and ver.step_sha256:
		digest, ext = ver.step_sha256, ".step"
	else:
		raise HTTPException(404, "No such file")
	return FileResponse(path_for(digest),
		filename=f"{part.file_stem}{ext}")

@app.get("/parts/{number}/where-used")
def where_used(number: str, user: User = Depends(current_user),
	       session: Session = Depends(get_session)):
	links = session.exec(select(BomLink).where(BomLink.child == number)).all()
	return [{"assembly": l.parent, "quantity": l.quantity} for l in links]

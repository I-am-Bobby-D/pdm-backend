from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def now():
	return datetime.now(timezone.utc)

class User(SQLModel, table=True):
	login: str = Field(primary_key=True) # Tailscale login
	name: str
	role: str # "viewer" | "engineer" | "lead"

class Counter(SQLModel, table=True):
	prefix: str = Field(primary_key=True) # e.g. "GB4-MEC"
	next_value: int = 1 # next number to hand out

class Part(SQLModel, table=True):
	number: str = Field(primary_key=True) # e.g. "GB4-MEC-0042"; unique by definition
	project: str
	subassembly: str
	kind: str # "part" | "assembly"
	description: str
	created_by: str = Field(foreign_key="user.login")
	created_at: datetime = Field(default_factory=now)

class Version(SQLModel, table=True):
	__table_args__ = (UniqueConstraint("part_number", "number"),) # no duplicate v3
	id: Optional[int] = Field(default=None, primary_key=True)
	part_number: str = Field(foreign_key="part.number")
	number: int # 1, 2, 3 ...
	native_sha256: str # vault address of the .SLDPRT/.SLDASM
	step_sha256: Optional[str] = None # vault address of the .step
	comment: str = ""
	author: str = Field(foreign_key="user.login")
	created_at: datetime = Field(default_factory=now)

class Lock(SQLModel, table=True): 
# part_number is the primary key, so a part can have at most ONE lock.
	part_number: str = Field(primary_key=True, foreign_key="part.number")
	holder: str = Field(foreign_key="user.login")
	since: datetime = Field(default_factory=now)

class BomLink(SQLModel, table=True):
# One row per (assembly, child part). Powers "contains" and "where used".
	parent: str = Field(primary_key=True, foreign_key="part.number")
	child: str = Field(primary_key=True, foreign_key="part.number")
	quantity: int = 1

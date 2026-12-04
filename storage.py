import hashlib
import os
import tempfile
from pathlib import Path

VAULT = Path(os.environ.get("VAULT_DIR", "./vault"))
CHUNK = 1024 * 1024 # read uploads 1 MB at a time; large assemblies never fill RAM

def path_for(digest: str) -> Path:
# Two-character subfolders keep any one folder from holding millions of files.
	return VAULT / "objects" / digest[:2] / digest

def store(upload) -> str:
#Stream an uploaded file into the vault. Returns its SHA-256 hex digest
	tmp_dir = VAULT / "tmp"
	tmp_dir.mkdir(parents=True, exist_ok=True)
	h = hashlib.sha256()
	with tempfile.NamedTemporaryFile(dir=tmp_dir, delete=False) as tmp:
		while chunk := upload.file.read(CHUNK):
			h.update(chunk)
			tmp.write(chunk)
	digest = h.hexdigest()
	final = path_for(digest)
	if final.exists():
		os.remove(tmp.name) # identical file already stored
	else:
		final.parent.mkdir(parents=True, exist_ok=True)
		os.replace(tmp.name, final) # atomic: the file appears whole or not at all
	return digest

import concurrent.futures
import requests

BODY = {"project": "GB4", "category": "MEC", "subassembly": "Tilt mechanism",
	"kind": "part", "description": "Stress test"}

def make(index):
	r = requests.post("http://127.0.0.1:8000/parts", json={**BODY, "description": f"Stress test {index}"})
	r.raise_for_status()
	return r.json()["key"]

with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
	keys = list(pool.map(make, range(50)))

assert len(set(keys)) == 50, "Duplicate part keys issued!"
print("OK: 50 unique keys", keys[0], "to", keys[-1])

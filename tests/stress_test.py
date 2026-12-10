import concurrent.futures
import requests

BODY = {"project": "GB4", "category": "MEC", "subassembly": "Tilt mechanism",
	"kind": "part", "description": "Stress test"}

def make(_):
	r = requests.post("http://127.0.0.1:8000/parts", json=BODY)
	r.raise_for_status()
	return r.json()["number"]

with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
	numbers = list(pool.map(make, range(50)))

assert len(set(numbers)) == 50, "Duplicate part numbers issued!"
print("OK: 50 unique numbers", numbers[0], "to", numbers[-1])

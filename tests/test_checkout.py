from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import pytest

from conftest import USERS


OWNER, OTHER, VIEWER, LEAD = (user[0] for user in USERS)


def lock_request(client, part, action, login):
    return client.post(
        f"/parts/{part}/{action}", headers={"Tailscale-User-Login": login}
    )


def concurrent_lock_requests(client, part, *requests):
    ready = Barrier(len(requests), timeout=5)

    def send(action, login):
        ready.wait()
        return lock_request(client, part, action, login)

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        futures = [pool.submit(send, action, login) for action, login in requests]
        return [future.result() for future in futures]


def read_lock(part):
    from sqlmodel import Session

    from db import engine
    from models import Lock

    with Session(engine) as session:
        lock = session.get(Lock, part)
        return (lock.holder, lock.since) if lock else None


@pytest.fixture
def part(client, request):
    response = client.post(
        "/parts",
        headers={"Tailscale-User-Login": OWNER},
        json={
            "project": "GB4",
            "subassembly": "Pan base",
            "category": "MEC",
            "kind": "part",
            "description": request.node.name,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["key"]


@pytest.mark.parametrize("action", ["checkout", "undo-checkout"])
def test_unknown_part_returns_404(client, action):
    response = lock_request(client, "UNKNOWN-PART", action, OWNER)

    assert response.status_code == 404
    assert response.json() == {"detail": "Unknown part"}


@pytest.mark.parametrize("action", ["checkout", "undo-checkout"])
def test_viewer_cannot_change_lock(client, part, action):
    response = lock_request(client, part, action, VIEWER)

    assert response.status_code == 403
    assert response.json() == {"detail": "Role 'viewer' cannot do this"}
    assert read_lock(part)[0] == OWNER


def test_checkout_and_undo_lifecycle(client, part):
    assert lock_request(client, part, "undo-checkout", OWNER).status_code == 200
    assert read_lock(part) is None

    response = lock_request(client, part, "checkout", OTHER)
    assert response.status_code == 200
    assert response.json() == {"locked_by": OTHER}
    acquired_lock = read_lock(part)
    assert acquired_lock[0] == OTHER

    repeated = lock_request(client, part, "checkout", OTHER)
    assert repeated.status_code == 200
    assert repeated.json() == {"locked_by": OTHER}
    assert read_lock(part) == acquired_lock

    blocked = lock_request(client, part, "checkout", OWNER)
    assert blocked.status_code == 409
    assert blocked.json() == {"detail": f"Checked out by {OTHER}"}

    for login in (OWNER, LEAD):
        forbidden = lock_request(client, part, "undo-checkout", login)
        assert forbidden.status_code == 403
        assert forbidden.json() == {"detail": f"Checked out by {OTHER}"}

    assert read_lock(part) == acquired_lock
    for login in (OTHER, OWNER):
        undone = lock_request(client, part, "undo-checkout", login)
        assert undone.status_code == 200
        assert undone.json() == {"locked_by": None}
        assert read_lock(part) is None


def test_concurrent_checkout_grants_one_owner(client, part):
    assert lock_request(client, part, "undo-checkout", OWNER).status_code == 200

    first, second = concurrent_lock_requests(
        client, part, ("checkout", OWNER), ("checkout", OTHER)
    )

    assert sorted([first.status_code, second.status_code]) == [200, 409]
    winner, loser, owner = (
        (first, second, OWNER) if first.status_code == 200 else (second, first, OTHER)
    )
    assert winner.json() == {"locked_by": owner}
    assert loser.json() == {"detail": f"Checked out by {owner}"}
    assert read_lock(part)[0] == owner


def test_concurrent_undo_and_checkout_have_a_serial_order(client, part):
    undone, contender = concurrent_lock_requests(
        client, part, ("undo-checkout", OWNER), ("checkout", OTHER)
    )

    assert undone.status_code == 200
    assert undone.json() == {"locked_by": None}
    if contender.status_code == 200:
        assert contender.json() == {"locked_by": OTHER}
        assert read_lock(part)[0] == OTHER
    else:
        assert contender.status_code == 409
        assert contender.json() == {"detail": f"Checked out by {OWNER}"}
        assert read_lock(part) is None


def test_database_contention_returns_retryable_error(client, part):
    from db import engine

    original_lock = read_lock(part)
    with engine.connect() as writer:
        writer.exec_driver_sql("BEGIN IMMEDIATE")
        checkout, undo = concurrent_lock_requests(
            client, part, ("checkout", OTHER), ("undo-checkout", OWNER)
        )

    for response in (checkout, undo):
        assert response.status_code == 503
        assert response.json() == {"detail": "Database is busy"}
        assert response.headers["Retry-After"] == "1"
    assert read_lock(part) == original_lock
    assert lock_request(client, part, "undo-checkout", OWNER).status_code == 200


def test_checkout_does_not_mask_unexpected_integrity_failure(client, part):
    from sqlalchemy import event
    from sqlalchemy.exc import IntegrityError
    from sqlmodel import Session

    from models import Lock

    assert lock_request(client, part, "undo-checkout", OWNER).status_code == 200

    def invalidate_new_lock(session, flush_context, instances):
        for row in session.new:
            if isinstance(row, Lock):
                row.holder = "missing-user@example.invalid"

    event.listen(Session, "before_flush", invalidate_new_lock)
    try:
        with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
            lock_request(client, part, "checkout", OWNER)
    finally:
        event.remove(Session, "before_flush", invalidate_new_lock)

    assert read_lock(part) is None


def test_checkin_validation_and_versioned_children(client):
    editor = {"Tailscale-User-Login": OWNER}
    viewer = {"Tailscale-User-Login": VIEWER}

    def create(category, kind, description):
        response = client.post("/parts", headers=editor, json={
            "project": "GB4", "subassembly": "Pan base", "category": category,
            "kind": kind, "description": description,
        })
        assert response.status_code == 201, response.text
        return response.json()["key"]

    def checkin(key, children="[]", *, supplied_version=None):
        data = {"children": children}
        if supplied_version is not None:
            data["version"] = supplied_version
        return client.post(f"/parts/{key}/checkin", headers=editor,
            data=data, files={"native": ("input.cad", key.encode())})

    child = create("MEC", "part", "BOM child")
    assembly = create("ASM", "assembly", "BOM frame")
    assert client.post("/parts/UNKNOWN/checkin", headers=editor).status_code == 404
    assert client.post(f"/parts/{assembly}/checkin", headers=editor).status_code == 422
    assert checkin(assembly, supplied_version="").status_code == 422
    assert checkin(assembly, supplied_version="1.0").status_code == 422
    wrong_version = checkin(assembly, "{}", supplied_version=2)
    assert wrong_version.status_code == 409
    assert wrong_version.json()["detail"] == "Version 0001 expected, got 0002"
    assert checkin(child).json()["version"] == 1

    entry = {"child": child, "version": 1, "quantity": 2}
    assert checkin(assembly, "").status_code == 400
    for invalid in ({}, ["child"], [{}], [{**entry, "quantity": 0}], [entry, entry],
                    [{**entry, "child": assembly}], [{**entry, "child": "UNKNOWN"}],
                    [{**entry, "version": 3}]):
        response = checkin(assembly, json.dumps(invalid))
        assert response.status_code == 400, response.text
    assert response.json()["detail"] == f"Child {child} version 0003 does not exist."
    assert client.get(f"/parts/{assembly}/versions", headers=viewer).json() == []
    assert read_lock(assembly)[0] == OWNER

    response = checkin(assembly, json.dumps([entry]))
    assert response.json() == {"version": 1, "file_name": f"{assembly}_BOM-frame"}
    assert client.get(f"/parts/{child}/versions/1/children", headers=viewer).json() == []
    assert client.get(f"/parts/{assembly}/versions/2/children", headers=viewer).status_code == 404
    assert client.get(f"/parts/{assembly}/versions/1/children", headers=viewer).json() == [entry]
    assert client.get(f"/parts/{child}/where-used", headers=viewer).json() == [
        {"assembly": assembly, "assembly_version": 1, "child_version": 1, "quantity": 2}
    ]
    assert checkin(assembly, "{}").status_code == 409
    assert lock_request(client, child, "checkout", OWNER).status_code == 200
    assert checkin(child, supplied_version=2).json()["version"] == 2
    assert lock_request(client, assembly, "checkout", OWNER).status_code == 200
    revised = {**entry, "version": 2, "quantity": 3}
    stale = checkin(assembly, json.dumps([revised]), supplied_version=1)
    assert stale.status_code == 409
    assert stale.json()["detail"] == "Version 0002 expected, got 0001"
    assert checkin(assembly, json.dumps([revised])).json() == {
        "version": 2, "file_name": f"{assembly}_BOM-frame",
    }
    assert client.get(f"/parts/{assembly}/versions/1/children", headers=viewer).json() == [entry]
    assert client.get(f"/parts/{assembly}/versions/2/children", headers=viewer).json() == [revised]
    assert client.get(f"/parts/{child}/where-used", headers=viewer).json() == [
        {"assembly": assembly, "assembly_version": 2, "child_version": 2, "quantity": 3}
    ]
    assert lock_request(client, assembly, "checkout", OWNER).status_code == 200
    assert checkin(assembly).json()["version"] == 3
    assert client.get(f"/parts/{assembly}/versions/3/children", headers=viewer).json() == []
    assert client.get(f"/parts/{child}/where-used", headers=viewer).json() == []
    download = client.get(f"/parts/{assembly}/versions/2/native", headers=viewer)
    assert download.headers["content-disposition"] == f'attachment; filename="{assembly}_BOM-frame.SLDASM"'

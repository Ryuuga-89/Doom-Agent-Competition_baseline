"""Offline recovery of a host operator's recorded Ingress routes."""

from contextlib import contextmanager
import json
from pathlib import Path
import shutil

from .owner import (ID, LABEL, MATCH_STATE, Unverified, check_creation, docker, identity,
                    inspect, lock_state, owner_names, state_path, write_state_json)


def _containers(owner):
    ids = docker("ps", "-aq", "--no-trunc", "--filter", f"label={LABEL}={owner}").splitlines()
    records = []
    for container_id in ids:
        record = inspect(container_id)
        if record["Id"] != container_id or (record["Config"].get("Labels") or {}).get(LABEL) != owner:
            raise Unverified("container ownership", [container_id])
        records.append(record)
    return records


def _bind(record, destination, *, writable):
    mounts = [mount for mount in record["Mounts"] if mount["Destination"] == destination]
    if len(mounts) == 1 and mounts[0]["Type"] == "bind" and mounts[0]["RW"] is writable:
        path = Path(mounts[0]["Source"])
        if path.is_absolute() and path.resolve() == path:
            return path
    return None


def _socket(path):
    try:
        identity(path)
    except (OSError, ValueError):
        return False
    return True


def _other_route(state, match_id, front):
    if match_id is None or front.parent != state / "routes" or front.is_symlink():
        return False
    other, _, slot = front.name.rpartition("-")
    if other == match_id or not ID.fullmatch(other) or slot not in ("0", "1"):
        return False
    used = state / "used" / other
    return used.is_file() or (used / slot).is_file()


def _receipt(state, route):
    return state / f"verified-{route.name}.json"


def _verified(state, front, web, container_id=None):
    receipt = _receipt(state, front)
    if not receipt.is_file() or receipt.is_symlink():
        return False
    record = json.loads(receipt.read_text())
    return record["web"] == str(web) and (container_id is None or record["container"] == container_id)


def _classify(state, edge, match_state, match_id, directories, records, paired):
    routes = state / "routes"
    relays, edges, unverified = {}, [], []
    for record in records:
        container_id = record["Id"]
        front = _bind(record, "/front", writable=True)
        web = _bind(record, "/human.sock", writable=False)
        if record["Name"] == "/" + edge and front is None and web is None and (
                _bind(record, "/routes", writable=False) == routes):
            edges.append(container_id)
        elif front in directories and web == directories[front] and (
                paired or _socket(web) or _verified(state, front, web, container_id)):
            if front in relays:
                unverified.append(container_id)
            relays[front] = container_id
        elif not (front and web and not web.is_relative_to(match_state) and _other_route(state, match_id, front)):
            unverified.append(container_id)

    for path in routes.glob("*"):
        if path in directories:
            verified = paired or path in relays or _verified(state, path, directories[path])
            if path.is_symlink() or not path.is_dir() or not verified:
                unverified.append(path)
        elif not _other_route(state, match_id, path):
            unverified.append(path)
    if unverified:
        raise Unverified("route ownership", unverified)
    return relays, edges


def _remove(ids):
    if ids:
        try:
            docker("rm", "-f", *ids)
        except Exception as exc:
            raise Unverified("container removal", ids) from exc


@contextmanager
def revoke_routes(state, match_state, match_id=None, web_sockets=None, *, known_unregistered=False):
    """Verify the match association and hold the Ingress lock through Battle cleanup."""
    state = state_path(state)
    with lock_state(state):
        binding = state / MATCH_STATE
        paired = binding.exists() or binding.is_symlink()
        if paired:
            if binding.is_symlink() or binding.read_text() != str(match_state) + "\n":
                raise ValueError("ingress state belongs to a different match state")
        elif web_sockets is None and not known_unregistered:
            raise Unverified("match association", [match_state])

        routes = state / "routes"
        if routes.is_symlink() or (routes.exists() and not routes.is_dir()):
            raise Unverified("route ownership", [routes])
        directories = {routes / f"{match_id}-{slot}": web for slot, web in (web_sockets or {}).items()}

        owner, edge, network = owner_names(state)
        check_creation(state, owner)
        records = _containers(owner)
        bound, edges = _classify(state, edge, match_state, match_id, directories, records, paired)
        if not paired:
            # Keep the original bind verification across a crash between removal and unlink.
            for path, container_id in bound.items():
                write_state_json(_receipt(state, path), {"web": str(directories[path]), "container": container_id})
        relays = list(bound.values())
        for path in directories:
            (path / "active").unlink(missing_ok=True)
        _remove(relays)
        remaining = _containers(owner)
        found = [record["Id"] for record in remaining if record["Id"] in relays
                 or _bind(record, "/front", writable=True) in directories]
        if found:
            raise Unverified("relay removal", found)
        for path in sorted(directories):
            if path.exists():
                shutil.rmtree(path)

        # Only the paired CLI can establish ownership of the shared edge and network.
        removed = relays
        if paired and not any(routes.glob("*")) and all(record["Id"] in edges for record in remaining):
            _remove(edges)
            removed += edges
            if _containers(owner):
                raise Unverified("edge removal", [edge])
            filters = ("--filter", f"label={LABEL}={owner}", "--filter", f"name=^{network}$")
            ids = docker("network", "ls", "-q", "--no-trunc", *filters).splitlines()
            for network_id in ids:
                try:
                    docker("network", "rm", network_id)
                except Exception as exc:
                    raise Unverified("network removal", [network_id]) from exc
            if docker("network", "ls", "-q", "--no-trunc", *filters):
                raise Unverified("network removal", [network])
            for part in ("routes", "configs", "leases"):
                path = state / part
                if path.exists():
                    shutil.rmtree(path)
        yield {"routes_revoked": sorted(path.name for path in directories), "containers_removed": removed}

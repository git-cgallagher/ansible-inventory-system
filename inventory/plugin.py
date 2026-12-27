#!/usr/bin/env python3
# Copyright (c) 2026 Chris Gallagher
# MIT License (see LICENSE)
"""Executable inventory script for the Ansible Inventory System: ansible -i plugin.py ...

It gives Ansible the same groups, hosts and variables as the collection's inventory plugin
(git_cgallagher.inventory.db), from the same export API. It is one file that needs only
Python 3.8+: no collection, and no Ansible in the interpreter that runs it. It must be
executable (chmod +x plugin.py) and may have any name.

    export AIS_URL=https://inventory.example.com AIS_TOKEN=ais_...
    ansible -i plugin.py tier_prod -m ping

A script takes no options from Ansible, so its settings are environment variables:

  AIS_URL              base URL of the server (required)
  AIS_TOKEN            bearer token, viewer role is enough (required)
  AIS_SUBTREE          only this node and what is below it, e.g. all.commercial.prod
  AIS_REVISION         pin the export to an inventory revision
  AIS_GROUP_SEPARATOR  separator in qualified group names (default _)
  AIS_EMIT_TAGS        emit the var-less tag groups (default true)
  AIS_TIMEOUT          HTTP timeout in seconds (default 30)
  AIS_VALIDATE_CERTS   validate the server's TLS certificate (default true)
  AIS_ETAG_STORE       where the last export is kept for revalidation (default ~/.cache/ais;
                       empty disables it). It never stands in for a server that is down.

When the inventory can't be fetched the script prints why and exits 1. Ansible only warns
about that unless ansible.cfg has any_unparsed_is_failed = True under [inventory].
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import ssl
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class InventoryError(Exception):
    """Anything that must fail the inventory, with a message for the operator."""


def env_int(name, default=None):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise InventoryError("%s must be a whole number, not %r" % (name, raw)) from None


def env_bool(name, default):
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise InventoryError("%s must be true or false, not %r" % (name, raw))


def export_url():
    base = os.environ.get("AIS_URL", "").strip().rstrip("/")
    if not base:
        raise InventoryError("set AIS_URL to the server's base URL")
    if not base.lower().startswith(("http://", "https://")):
        raise InventoryError("AIS_URL must start with http:// or https://, not %r" % base)
    # Same parameters in the same order as the db plugin, so both share one ETag store entry.
    params = {
        "group_separator": os.environ.get("AIS_GROUP_SEPARATOR") or "_",
        "emit_tags": "true" if env_bool("AIS_EMIT_TAGS", True) else "false",
    }
    if os.environ.get("AIS_SUBTREE"):
        params["subtree"] = os.environ["AIS_SUBTREE"]
    revision = env_int("AIS_REVISION")
    if revision is not None:
        params["revision"] = revision
    return "%s/api/v1/export?%s" % (base, urlencode(params))


def store_path(url):
    """The db plugin's store file for this URL, or None when the store is disabled."""
    store_dir = os.environ.get("AIS_ETAG_STORE", "~/.cache/ais")
    if not store_dir:
        return None
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    return os.path.join(os.path.expanduser(store_dir), "export-%s.json" % digest)


def read_store(path):
    try:
        with open(path, encoding="utf-8") as fh:
            stored = json.load(fh)
        return stored if stored["etag"] and stored["data"] is not None else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_store(path, url, etag, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".etag-")
        with os.fdopen(fd, "w") as fh:
            json.dump({"etag": etag, "url": url, "data": data}, fh)
        os.replace(tmp, path)
    except OSError:
        pass  # the store is an optimisation; never fail the inventory over it


def server_detail(exc):
    """`: <detail>` from a FastAPI error body, or nothing."""
    try:
        return ": %s" % json.loads(exc.read())["detail"]
    except Exception:  # noqa: BLE001 - the status alone is still a useful message
        return ""


def fetch_export():
    url = export_url()
    token = os.environ.get("AIS_TOKEN", "").strip()
    if not token:
        raise InventoryError("set AIS_TOKEN to a viewer token (ais token create)")
    headers = {"Accept": "application/json", "Authorization": "Bearer %s" % token}
    path = store_path(url)
    stored = read_store(path) if path else None
    if stored:
        headers["If-None-Match"] = stored["etag"]
    context = None if env_bool("AIS_VALIDATE_CERTS", True) else ssl._create_unverified_context()
    timeout = env_int("AIS_TIMEOUT", 30)
    try:
        with urlopen(Request(url, headers=headers), timeout=timeout, context=context) as resp:
            data = json.loads(resp.read())
            etag = resp.headers.get("ETag")
    except HTTPError as exc:
        if exc.code == 304 and stored:
            return stored["data"]
        if exc.code in (401, 403):
            raise InventoryError("%s rejected the token (%s); check AIS_TOKEN" % (url, exc.code)) from None
        raise InventoryError("%s answered %s%s" % (url, exc.code, server_detail(exc))) from None
    except Exception as exc:  # noqa: BLE001 - refused, DNS, TLS, timeout, a body that is not JSON
        raise InventoryError("failed to fetch %s: %s" % (url, exc)) from None
    if path and etag:
        write_store(path, url, etag, data)
    return data


def script_inventory(export):
    """The export in Ansible's inventory script format.

    Every group carries all three keys even when empty: Ansible reads a group with none of
    them as a host of that name. ``_meta.hostvars`` spares it one ``--host`` call per host.
    """
    result = {"_meta": {"hostvars": {name: host["vars"] for name, host in export["hosts"].items()}}}
    groups = {
        name: {"hosts": group["hosts"], "vars": dict(group["vars"]), "children": group["children"]}
        for name, group in export["groups"].items()
    }
    for name, members in export.get("tags", {}).items():
        groups[name] = {"hosts": members, "vars": {}, "children": []}
    if "_meta" in groups:
        raise InventoryError("a group named _meta can't be used with an inventory script; use the db plugin")
    groups["all"]["vars"]["inventory_revision"] = export["revision"]
    result.update(groups)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--list", action="store_true", help="print the whole inventory (what Ansible calls)")
    action.add_argument("--host", metavar="NAME", help="print the variables set on one host itself, without its groups'")
    args = parser.parse_args(argv)
    try:
        inventory = script_inventory(fetch_export())
        if args.host is not None:
            hostvars = inventory["_meta"]["hostvars"]
            if args.host not in hostvars:
                raise InventoryError("no host named %r in this inventory" % args.host)
            inventory = hostvars[args.host]
    except InventoryError as exc:
        print("ais: %s" % exc, file=sys.stderr)
        return 1
    json.dump(inventory, sys.stdout)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())

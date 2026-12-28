"""End-to-end harness: the real ``ais`` command, a real server process, real Ansible.

Nothing here imports the server. A test talks to it the way a user does: the ``ais`` CLI, HTTP,
the collection as *installed* from its built tarball, and ``ansible``, ``ansible-playbook`` and
``ansible-inventory`` as separate processes.

- ``AIS_E2E_ANSIBLE_BIN``: directory of the Ansible to test *as the consumer* (default: the one
  next to this Python). The server keeps its own ansible-core, so an older release can be tested
  against it.
- ``AIS_E2E_DATABASE_URL``: a PostgreSQL URL to run on instead of SQLite. Its ``public`` schema is
  dropped for every server, so the database's name must contain ``e2e``.
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field

import httpx
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SEED = ROOT / "examples" / "seed.yml"
COLLECTION = ROOT / "collection" / "ansible_collections" / "appalachiancloud" / "ais"
OLD_NAME = ROOT / "collection" / "ansible_collections" / "git_cgallagher" / "inventory"
PLAYBOOKS = pathlib.Path(__file__).parent / "playbooks"
SERVER_BIN = pathlib.Path(sys.executable).parent
ANSIBLE_BIN = pathlib.Path(os.environ.get("AIS_E2E_ANSIBLE_BIN") or SERVER_BIN)
WEB = "all.commercial.prod.dc1.web"


def clean_env(**extra: str) -> dict[str, str]:
    """The caller's environment without its AIS_* and ANSIBLE_* settings."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AIS_", "ANSIBLE_"))}
    env.update(LC_ALL="C.UTF-8", PYTHONWARNINGS="ignore", **extra)
    return env


# --------------------------------------------------------------------- server


def _fresh_database(directory: pathlib.Path) -> str:
    url = os.environ.get("AIS_E2E_DATABASE_URL")
    if not url:
        return f"sqlite:///{directory}/ais.db"
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    if "e2e" not in (make_url(url).database or ""):
        raise pytest.UsageError("AIS_E2E_DATABASE_URL: the database is wiped, so its name must contain 'e2e'")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    return url


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Api:
    """HTTP with one bearer token; ``write`` sends the current revision as ``If-Match``."""

    def __init__(self, url: str, token: str | None):
        self.token = token
        self.http = httpx.Client(base_url=f"{url}/api/v1", headers={"Authorization": f"Bearer {token}"} if token else {}, timeout=30)

    def get(self, path: str, **params):
        r = self.http.get(path, params=params)
        assert r.status_code == 200, f"GET {path}: {r.status_code} {r.text}"
        return r.json()

    @property
    def revision(self) -> int:
        revisions = self.get("/revisions", limit=1)
        return revisions[0]["id"] if revisions else 0

    def send(self, method: str, path: str, body=None, *, if_match: int | None = None, **headers: str) -> httpx.Response:
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        headers["If-Match"] = f'"{self.revision if if_match is None else if_match}"'
        return self.http.request(method, path, json=body, headers=headers)

    def write(self, method: str, path: str, body=None, **headers: str) -> dict:
        r = self.send(method, path, body, **headers)
        assert r.is_success, f"{method} {path}: {r.status_code} {r.text}"
        return r.json()

    def node_id(self, path: str) -> int:
        return self.get(f"/nodes/{path}")["id"]

    def set_var(self, path: str, key: str, value, **headers: str) -> dict:
        return self.write("PUT", f"/nodes/{self.node_id(path)}/vars/{key}", {"value": value}, **headers)

    def render(self, **body) -> dict:
        r = self.http.post("/render", json=body)
        assert r.status_code == 200, r.text
        return r.json()


@dataclass
class Server:
    directory: pathlib.Path
    extra_env: dict[str, str] = field(default_factory=dict)
    process: subprocess.Popen | None = None

    def __post_init__(self) -> None:
        self.database = _fresh_database(self.directory)
        self.url = f"http://127.0.0.1:{free_port()}"

    @property
    def env(self) -> dict[str, str]:
        return clean_env(AIS_DATABASE_URL=self.database, **{"AIS_SNAPSHOT_POLL_SECONDS": "0.5", **self.extra_env})

    def ais(self, *args: str, ok: bool = True) -> subprocess.CompletedProcess:
        """Run the ``ais`` command against this server's database."""
        out = subprocess.run([str(SERVER_BIN / "ais"), *args], capture_output=True, text=True, env=self.env, cwd=self.directory)
        if ok:
            assert out.returncode == 0, f"ais {args}: {out.stdout}{out.stderr}"
        return out

    def token(self, role: str, *args: str) -> str:
        email = f"{role}@example.com"
        self.ais("user", "create", email, "--role", role, "--no-password", ok=False)  # exists the second time
        return self.ais("token", "create", "--user", email, *args).stdout.split()[-1]

    def start(self) -> None:
        with open(self.directory / "server.log", "ab") as log:
            self.process = subprocess.Popen(
                [str(SERVER_BIN / "ais"), "serve", "--port", self.url.rsplit(":", 1)[1]], stdout=log, stderr=log, env=self.env, cwd=self.directory
            )
        for _ in range(200):
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(f"{self.url}/healthz").status_code == 200:
                    return
            if self.process.poll() is not None:
                break
            time.sleep(0.1)
        raise AssertionError(f"the server did not start:\n{self.log}")

    def stop(self, sig: signal.Signals = signal.SIGTERM) -> None:
        if self.process and self.process.poll() is None:
            self.process.send_signal(sig)
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    @property
    def log(self) -> str:
        return (self.directory / "server.log").read_text()


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """A server on the example tree, shared by one test file."""
    srv = Server(tmp_path_factory.mktemp("server"))
    srv.ais("import", str(SEED))
    srv.start()
    yield srv
    srv.stop()
    assert "Traceback" not in srv.log, srv.log  # no request of any test may crash the server


@pytest.fixture(scope="module")
def editor(server) -> Api:
    return Api(server.url, server.token("editor"))


@pytest.fixture(scope="module")
def viewer(server) -> Api:
    return Api(server.url, server.token("viewer"))


# -------------------------------------------------------------------- Ansible


def _install(tmp: pathlib.Path, *sources: pathlib.Path) -> pathlib.Path:
    """Build and install collections the way a user gets them: what a tarball leaves out is
    missing here too."""
    env = clean_env(ANSIBLE_HOME=str(tmp / "home"))
    galaxy = str(ANSIBLE_BIN / "ansible-galaxy")
    for source in sources:
        subprocess.run([galaxy, "collection", "build", str(source), "--output-path", str(tmp)], check=True, capture_output=True, env=env)
    tarballs = sorted(map(str, tmp.glob("*.tar.gz")))
    assert len(tarballs) == len(sources)
    subprocess.run([galaxy, "collection", "install", *tarballs, "-p", str(tmp / "installed"), "--offline"], check=True, capture_output=True, env=env)
    return tmp / "installed"


@pytest.fixture(scope="session")
def collections(tmp_path_factory) -> pathlib.Path:
    return _install(tmp_path_factory.mktemp("collection"), COLLECTION)


@pytest.fixture(scope="session")
def collections_with_old_name(tmp_path_factory) -> pathlib.Path:
    """The collection plus ``git_cgallagher.inventory``, which redirects its old name."""
    return _install(tmp_path_factory.mktemp("collection_old_name"), COLLECTION, OLD_NAME)


@dataclass
class Controller:
    """An Ansible controller in its own directory, pointed at one server."""

    directory: pathlib.Path
    collections: pathlib.Path
    url: str
    token: str

    def __post_init__(self) -> None:
        self.db = self.directory / "ais.yml"
        self.db.write_text(f"plugin: appalachiancloud.ais.db\nurl: {self.url}\n")
        self.script = self.directory / "plugin.py"
        shutil.copyfile(ROOT / "inventory" / "plugin.py", self.script)
        self.script.chmod(0o755)

    def source(self, kind: str) -> pathlib.Path:
        return {"db": self.db, "script": self.script}[kind]

    def run(self, command: str, *args: str, ok: bool | None = True, **env: str) -> subprocess.CompletedProcess:
        full = clean_env(
            AIS_URL=self.url,
            AIS_TOKEN=self.token,
            AIS_ETAG_STORE=str(self.directory / "etag"),
            ANSIBLE_HOME=str(self.directory / "home"),
            ANSIBLE_COLLECTIONS_PATH=str(self.collections),
            ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED="1",
            ANSIBLE_LOCALHOST_WARNING="0",
            ANSIBLE_NOCOLOR="1",
            ANSIBLE_RETRY_FILES_ENABLED="0",
            PATH=f"{SERVER_BIN}{os.pathsep}{os.environ['PATH']}",
        )
        full.update(env)
        out = subprocess.run([str(ANSIBLE_BIN / command), *map(str, args)], capture_output=True, text=True, env=full, cwd=self.directory, timeout=180)
        if ok is not None:
            assert (out.returncode == 0) is ok, f"{command} {args} exited {out.returncode}:\n{out.stdout}\n{out.stderr}"
        return out

    def inventory(self, *args: str, **env: str) -> dict:
        return json.loads(self.run("ansible-inventory", *args, **env).stdout)

    def hostvars(self, source, **env: str) -> dict[str, dict]:
        return self.inventory("-i", source, "--list", **env)["_meta"]["hostvars"]

    def hosts(self, source, pattern: str, *args: str) -> set[str]:
        out = self.run("ansible", "-i", source, pattern, "--list-hosts", *args).stdout
        return {line.strip() for line in out.splitlines()[1:] if line.strip()}

    def module(self, name: str, /, *flags: str, ok: bool = True, **args) -> dict:
        """One ad-hoc module call; ``flags`` such as ``--check``. Returns the module's result."""
        out = self.run("ansible", "localhost", "-i", "localhost,", "-c", "local", "-m", f"appalachiancloud.ais.{name}", "-a", json.dumps(args), *flags, ok=ok)
        # "localhost | CHANGED => {json}", after whatever else Ansible printed
        return json.loads(out.stdout[out.stdout.index("=> {", out.stdout.index("localhost | ")) + 3 : out.stdout.rindex("}") + 1])

    def play(self, name: str, *args: str, source: str = "db", ok: bool | None = True, **extra_vars) -> "PlayResult":
        """Run ``playbooks/<name>.yml``; the JSON callback makes every task result readable."""
        out = self.run(
            "ansible-playbook", "-i", self.source(source), PLAYBOOKS / f"{name}.yml", "-e", json.dumps(extra_vars), *args, ok=ok, ANSIBLE_STDOUT_CALLBACK="json_lines_e2e",
            ANSIBLE_CALLBACK_PLUGINS=str(PLAYBOOKS / "callback_plugins"),
        )
        return PlayResult(out)


class PlayResult:
    def __init__(self, out: subprocess.CompletedProcess):
        self.returncode, self.stdout, self.stderr = out.returncode, out.stdout, out.stderr
        rows = [json.loads(line[4:]) for line in out.stdout.splitlines() if line.startswith("E2E ")]
        self.tasks = [r for r in rows if "task" in r]
        self.stats = next((r["stats"] for r in rows if "stats" in r), {})

    def result(self, task: str, host: str = "localhost") -> dict:
        found = [t["result"] for t in self.tasks if t["task"] == task and t["host"] == host]
        assert found, f"no result of {task!r} on {host}:\n{self.stdout}\n{self.stderr}"
        return found[-1]

    @property
    def changed(self) -> int:
        return sum(s["changed"] for s in self.stats.values())


@pytest.fixture()
def controller(server, editor, collections, tmp_path) -> Controller:
    return Controller(tmp_path, collections, server.url, editor.token)

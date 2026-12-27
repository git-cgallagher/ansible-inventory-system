"""Both ways into Ansible, the ``db`` plugin and the ``plugin.py`` script, from a play's side."""

from __future__ import annotations

import json

import pytest

from conftest import SEED, WEB, Api, free_port

SOURCES = ["db", "script"]

# One value of each kind that a JSON or YAML hop could bend, set on the web group.
VALUES = {
    "v_true": True,
    "v_one": 1,
    "v_float": 1.0,
    "v_big": 9007199254740993,
    "v_string_number": "0644",
    "v_string_bool": "yes",
    "v_empty": "",
    "v_unicode": "naïve ☃ 日本",
    "v_multiline": "a\n  b\n",
    "v_quotes": "it's \"quoted\" \\ back",
    "v_nested": {"list": [1, "1", True, {"deep": []}], "80": "port"},
    "v_template": "{{ inventory_hostname }}:{{ http_port | int + 1 }}",
    "v_in_tier": "{{ 'tier_prod' in group_names }}",
    "v_groups": "{{ group_names | join(',') }}",
    "v_raw": "{% raw %}{{ literal }}{% endraw %}",
}


@pytest.fixture(scope="module", autouse=True)
def tree(editor):
    for key, value in VALUES.items():
        editor.set_var(WEB, key, value)
    for name in ("lone01", "tagged01"):  # directly under all: Ansible's ``ungrouped``, unless a tag holds it
        editor.write("POST", "/nodes", {"parent_path": "all", "name": name, "kind": "host"})
    editor.write("PUT", "/tags/only-tag", {"members": ["all.tagged01"]})
    editor.write("PUT", "/tags/patch-wave-1", {"members": [f"{WEB}.web01", "all.federal"]})


@pytest.mark.parametrize("source", SOURCES)
def test_a_play_sees_what_the_server_renders(controller, viewer, tmp_path, source):
    """Host by host, after Jinja and with its types: the values a task gets equal the render's."""
    hosts = sorted(viewer.get("/export")["hosts"])
    rendered = {h: viewer.render(host=h) for h in hosts}
    assert all(not r["errors"] for r in rendered.values())
    out = tmp_path / "seen"
    out.mkdir()
    keys = {h: sorted(r["rendered"]) for h, r in rendered.items()}
    for group in sorted({tuple(k) for k in keys.values()}):  # hosts that share a key set, one play
        controller.play("facts_seen", source=source, out=str(out), keys=[*group, "group_names"], target=":".join(h for h in hosts if tuple(keys[h]) == group))
    for host in hosts:
        seen = json.loads((out / f"{host}.json").read_text())
        assert seen.pop("group_names") == rendered[host]["group_names"], host
        assert json.dumps(seen, sort_keys=True) == json.dumps(rendered[host]["rendered"], sort_keys=True), host
    assert rendered["lone01"]["group_names"] == ["ungrouped"] and rendered["tagged01"]["group_names"] == ["only_tag"]


def test_both_sources_give_the_same_inventory(controller):
    for args in (["--list"], ["--list", "--export"], ["--graph", "--vars"]):
        assert controller.run("ansible-inventory", "-i", controller.db, *args).stdout == controller.run("ansible-inventory", "-i", controller.script, *args).stdout


@pytest.mark.parametrize("source", SOURCES)
def test_host_patterns(controller, source):
    src = controller.source(source)
    assert controller.hosts(src, "commercial_prod") == {"web01", "web02", "db01"}
    assert controller.hosts(src, "tier_prod:&datacenter_dc1") == {"web01", "web02", "db01"}
    assert controller.hosts(src, "tier_prod:!commercial") == {"fed-edge01", "fed-web01"}
    assert controller.hosts(src, "patch_wave_1") == {"web01", "fed-edge01", "fed-web01"}
    assert controller.hosts(src, "~.*web.*:!tier_lab", "--limit", "patch_wave_1") == {"web01", "fed-web01", "fed-edge01"}
    assert controller.hosts(src, "commercial_prod_dc1_web[0]") == {"web01"}


@pytest.mark.parametrize("source", SOURCES)
def test_beside_other_inventories(controller, tmp_path, source):
    """A static file, a group_vars directory and ``constructed`` on top, with Ansible's usual
    precedence: files beside the inventory beat the server, extra vars beat both."""
    static = tmp_path / "zz-static.ini"
    static.write_text("[bastions]\nbastion01 ansible_host=10.0.9.9\n[tier_prod]\nbastion01\n")
    constructed = tmp_path / "zzz.constructed.yml"
    constructed.write_text(
        "plugin: ansible.builtin.constructed\nstrict: false\ngroups: {tls: http_port | default(0) | int == 443}\n"
        "keyed_groups: [{key: site_code, prefix: site}]\ncompose: {url: \"'https://' ~ ansible_host\"}\n"
    )
    (tmp_path / "group_vars").mkdir()
    (tmp_path / "group_vars" / "commercial_prod.yml").write_text("log_level: from_file\n")
    args = [a for s in (controller.source(source), static, constructed) for a in ("-i", s)]
    data = controller.inventory(*args, "--list")
    hostvars = data["_meta"]["hostvars"]
    assert "bastion01" in data["tier_prod"]["hosts"] and "web01" in data["tier_prod"]["hosts"]
    assert set(data["tls"]["hosts"]) == {"fed-web01", "fed-edge01"}
    assert set(data["site_DC1"]["hosts"]) == {"web01", "web02", "db01"}
    assert hostvars["web01"]["log_level"] == "from_file" and hostvars["fed-web01"]["log_level"] == "info"
    # the server's root variables reach hosts of the other file through ``all``, like any inventory
    assert hostvars["bastion01"]["ntp_server"] == "time.example.com" and "inventory_revision" in hostvars["bastion01"]
    seen = controller.run("ansible", "web01", *args, "-c", "local", "-m", "debug", "-a", "msg={{ log_level }}/{{ url }}", "-e", "log_level=cli").stdout
    assert '"msg": "cli/https://10.1.1.11"' in seen


@pytest.mark.parametrize("source", SOURCES)
def test_two_subtrees_and_a_pinned_revision(controller, editor, source, tmp_path):
    before = editor.revision
    editor.set_var("all.federal", "pinned_test", "new")

    def fetch(**options):
        if source == "script":
            return controller.hostvars(controller.script, **{f"AIS_{k.upper()}": str(v) for k, v in options.items()})
        pinned = tmp_path / "pinned.ais.yml"
        pinned.write_text(controller.db.read_text() + "".join(f"{k}: {v}\n" for k, v in options.items()))
        return controller.hostvars(pinned)

    try:
        assert set(fetch(subtree="all.federal")) == {"fed-edge01", "fed-web01"}
        assert fetch(subtree="all.federal")["fed-web01"]["ntp_server"] == "time.example.com"  # still inherits from above
        old = fetch(revision=before)["fed-web01"]
        assert "pinned_test" not in old and old["inventory_revision"] == before
        assert fetch()["fed-web01"]["pinned_test"] == "new"
    finally:
        editor.write("DELETE", f"/nodes/{editor.node_id('all.federal')}/vars/pinned_test")


@pytest.mark.parametrize("source", SOURCES)
def test_a_broken_source_stops_the_play(controller, server, tmp_path, source):
    """Server gone, token revoked: the run fails before any task, even with a warm ETag store."""
    controller.hostvars(controller.source(source))
    token = server.token("viewer", "--name", f"revoke-{source}")
    controller.token = token
    controller.hostvars(controller.source(source))
    me = Api(server.url, token)
    listed = next(t for t in me.get("/tokens") if t["name"] == f"revoke-{source}")
    assert me.http.delete(f"/tokens/{listed['id']}").status_code == 204
    out = controller.play("facts_seen", source=source, ok=False, out=str(tmp_path), keys=["ntp_server"])
    assert not out.tasks and "rejected the token (401)" in " ".join(out.stderr.split())

    controller.url = f"http://127.0.0.1:{free_port()}"
    controller.db.write_text(f"plugin: git_cgallagher.inventory.db\nurl: {controller.url}\n")
    out = controller.play("facts_seen", source=source, ok=False, out=str(tmp_path), keys=["ntp_server"])
    assert not out.tasks and "failed to fetch" in " ".join(out.stderr.split())


def test_the_example_config_works_as_documented(controller, server):
    """``examples/`` as a new user runs it: its ansible.cfg, only the URL and token given."""
    cfg = SEED.parent / "ansible.cfg"
    out = controller.run("ansible-inventory", "-i", controller.db, "--graph", ANSIBLE_CONFIG=str(cfg), ANSIBLE_COLLECTIONS_PATH=str(SEED.parents[1] / "collection"))
    assert "@commercial_prod_dc1_web:" in out.stdout

"""docker-compose.yml, the one stack: the writer and the frontend's page on one shared volume, and an offline stack
smoke. Read as text (standard library only, no docker): comments are dropped, a block is the lines under `name:`
that are deeper than it. Then the smoke's own check (tests/stack_smoke.py) on crafted answers.
"""

import inspect
import json
import math
import re
from pathlib import Path

import pytest

from dtaostats import choices
from . import golden_node, stack_smoke, test_main
from .fakes import GOLDEN_CLOCK, GOLDEN_JSON_SHA256, SELFCHECK_NETUID, WRITE_TIME
from .test_network import HOST, LOCAL_NODE

REPO = Path(__file__).resolve().parents[1]
TEXT = (REPO / "docker-compose.yml").read_text()
# full-line comments out, and inline " # ..." comments (the context's ".git#<sha>" has no space before "#")
LINES = ["" if line.lstrip().startswith("#") else re.sub(r"\s+#\s.*$", "", line) for line in TEXT.splitlines()]
SMOKE = ("node-standin", "backend-smoke", "web-smoke", "smoke")
# the frontend's repo at a full sha: a build by git URL + sha needs a repo whose refs carry the sha
CONTEXT = re.compile(r'    context: "\$\{P1_CONTEXT-https://github\.com/randy707-star/dtaostats_frontend\.git#[0-9a-f]{40}\}"')
PYTHON = "    image: python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b\n"
SMOKE_CONTEXT = "mkdir ../p1-<sha> && git -C ../dtaostats_frontend archive <sha> | tar -x -C ../p1-<sha>"
SMOKE_UP = ("P1_CONTEXT=../p1-<sha> docker compose -p coldev-p2-smoke --profile smoke up --build "
            "--exit-code-from smoke smoke")
SMOKE_DOWN = "docker compose -p coldev-p2-smoke --profile smoke down -v"
# Every key of the anchor and of each service, in order. Nothing else can sit beside them: no port, no
# `privileged`, no override of the frontend's hardening, and nothing that reaches web and web-smoke through the
# anchor.
KEYS = {
    "x-web": ["build", "read_only", "tmpfs", "cap_drop", "security_opt", "healthcheck"],
    "backend": ["build", "network_mode", "environment", "volumes", "read_only", "healthcheck", "stop_grace_period",
                "cpus", "mem_limit", "restart"],
    "web": ["<<", "volumes", "ports", "restart"],
    "node-standin": ["profiles", "image", "user", "read_only", "working_dir", "environment", "volumes", "command",
                     "healthcheck", "networks"],
    "backend-smoke": ["profiles", "build", "read_only", "environment", "command", "volumes", "depends_on", "networks"],
    "web-smoke": ["<<", "profiles", "volumes", "networks"],
    "smoke": ["profiles", "image", "user", "read_only", "working_dir", "environment", "volumes", "command",
              "depends_on", "networks"],
}
# What each smoke service waits for: only smoke services. Never backend (the writer that reads the live node) or
# web (the published page): `up ... smoke` starts every service in this closure.
NEEDS = {"node-standin": set(), "backend-smoke": {"node-standin"}, "web-smoke": set(),
         "smoke": {"backend-smoke", "web-smoke"}}
HEALTHCHECK = ('  healthcheck:\n    test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]\n'
               "    interval: 30s\n    timeout: 3s\n    retries: 3\n    start_period: 5s\n")
# What each service mounts, its environment and its command, exactly ("" = none). Nothing else is mounted: no
# docker socket, no host path; nothing else is set or run.
VOLUMES = {"backend": ["data:/data"], "web": ["data:/srv/data:ro"], "node-standin": [".:/repo:ro"],
           "backend-smoke": ["smoke-data:/data"], "web-smoke": ["smoke-data:/srv/data:ro"], "smoke": [".:/repo:ro"]}
ENVIRONMENT = {
    # the loop's settings, each with its default; the node is the subtensor node on the same machine
    "backend": ("    environment:\n"
                f'      NODE_URL: "${{NODE_URL-{LOCAL_NODE}}}"\n'
                '      REQUEST_SPACING: "${REQUEST_SPACING-0.0}"\n'
                '      POLL_SECONDS: "${POLL_SECONDS-1.0}"\n'
                '      RETENTION_BLOCKS: "${RETENTION_BLOCKS-7200}"\n'
                '      CATCH_UP_BLOCKS: "${CATCH_UP_BLOCKS-100}"\n'
                '      HORIZONS: "${HORIZONS-7200,50400,201600}"\n'
                '      SIM_WORKERS: "${SIM_WORKERS-3}"\n'
                "      LOG_LEVEL:\n"
                # the eight modelling choices pass through bare: unset on the host, unset in the container (the default)
                + "".join(f"      {name}:\n" for name in choices.OPTIONS)),
    "web": "",
    "node-standin": '    environment:\n      PYTHONDONTWRITEBYTECODE: "1"\n',
    # the golden run's pacing, so the smoke's served wall_seconds bound holds; every other setting its default
    "backend-smoke": '    environment:\n      NODE_URL: http://node-standin:8765\n      REQUEST_SPACING: "2.0"\n',
    "web-smoke": "",
    "smoke": '    environment:\n      PYTHONDONTWRITEBYTECODE: "1"\n',
}
COMMAND = {
    "backend": "",
    "web": "",
    "node-standin": '    command: ["python", "-m", "tests.golden_node", "8765", "0.0.0.0"]\n',
    "backend-smoke": f'    command: ["--once", "--selfcheck-netuid", "{SELFCHECK_NETUID}"]\n',
    "web-smoke": "",
    "smoke": '    command: ["python", "-m", "tests.stack_smoke", "http://web-smoke:8080"]\n',
}


def indent(line):
    return len(line) - len(line.lstrip())


def block(header, depth):
    """The lines under `header` (at this depth) that are deeper than it, as text, comments out: the blank lines
    they leave are dropped as entry() drops them, so a comment-only edit inside an exact block still passes."""
    start = LINES.index(" " * depth + header)
    lines = []
    for line in LINES[start + 1:]:
        if not line.strip():
            continue
        if indent(line) <= depth:
            break
        lines.append(line)
    return "\n".join(lines) + "\n"


def service(name):
    return block(name + ":", 2)


def services():
    return re.findall(r"^  ([a-z-]+):$", block("services:", 0), re.M)


def keys(text, depth):
    """The keys of the lines of `text` at this depth, in order. A line there that is not a plain `key:` reads as
    itself, so a quoted or flow-style key is never missed."""
    found = []
    for line in text.splitlines():
        if line.strip() and indent(line) == depth:
            plain = re.fullmatch(r" *(<<|[a-z][a-z_-]*):(?: .*)?", line)
            found.append(plain.group(1) if plain else line)
    return found


def entry(text, key, depth):
    """The line `key:` at this depth in `text` with the deeper lines under it (blank lines, where comments were,
    out), as text; "" when there is none."""
    lines = [line for line in text.splitlines() if line.strip()]
    for start, line in enumerate(lines):
        if indent(line) == depth and re.match(rf" *{re.escape(key)}:(?: |$)", line):
            end = start + 1
            while end < len(lines) and indent(lines[end]) > depth:
                end += 1
            return "".join(line + "\n" for line in lines[start:end])
    return ""


def depends(lines):
    """The services a service block depends on, in either form: a map of names or a list of them."""
    under = entry(lines, "depends_on", 4)
    return {found.group(1) or found.group(2)
            for found in re.finditer(r"^      (?:([a-z-]+):|- ([a-z-]+))$", under, re.M)}


def test_a_plain_up_starts_the_writer_and_the_page_and_nothing_of_the_smoke():
    assert keys("\n".join(LINES), 0) == ["name", "x-web", "services", "networks", "volumes"]
    assert services() == ["backend", "web", *SMOKE]
    assert [name for name in services() if "    profiles:" not in service(name)] == ["backend", "web"]
    assert all('    profiles: ["smoke"]\n' in service(name) for name in SMOKE)


def test_web_is_the_frontends_image_from_its_repo_at_a_full_sha_with_the_sibling_clone_override():
    assert [line for line in LINES if "P1_CONTEXT" in line] == [line for line in LINES if CONTEXT.fullmatch(line)]
    assert len([line for line in LINES if CONTEXT.fullmatch(line)]) == 1
    assert "coldev-io" not in TEXT  # anywhere, comments included: upstream holds the frontend's sha only after a merge
    above = TEXT.split("    context:")[0].rsplit("x-web:", 1)[1]  # the note just above the context line
    assert "After the" in above and "owners' frontend repo" in above and "the override stays" in above
    assert block("build:", 2) == [line for line in LINES if CONTEXT.fullmatch(line)][0] + "\n"


def test_web_serves_the_writers_volume_read_only_and_asks_no_other_server():
    web = service("web")
    assert web.startswith("    <<: *web\n")
    assert entry(web, "volumes", 4) == "    volumes:\n      - data:/srv/data:ro\n"
    assert "      - data:/data\n" in service("backend")
    assert "DATA_URL" not in "\n".join(LINES)  # no DATA_URL in any service: the page reads the writer's files only
    assert entry(web, "ports", 4) == '    ports:\n      - "${PORT:-8080}:8080"\n'
    assert entry(web, "restart", 4) == "    restart: unless-stopped\n"


def test_the_anchor_and_every_service_have_exactly_their_keys():
    assert keys(block("x-web: &web", 0), 2) == KEYS["x-web"]
    for name in services():
        assert keys(service(name), 4) == KEYS.get(name), name


def test_web_and_web_smoke_have_the_frontends_runtime_hardening_and_nothing_overrides_it():
    anchor = block("x-web: &web", 0)
    assert entry(anchor, "read_only", 2) == "  read_only: true\n"
    assert entry(anchor, "tmpfs", 2) == "  tmpfs:\n    - /tmp:size=64m\n"
    assert entry(anchor, "cap_drop", 2) == "  cap_drop:\n    - ALL\n"
    assert entry(anchor, "security_opt", 2) == "  security_opt:\n    - no-new-privileges:true\n"
    assert entry(anchor, "healthcheck", 2) == HEALTHCHECK
    for name in ("web", "web-smoke"):
        assert service(name).startswith("    <<: *web\n"), name
        assert not set(KEYS["x-web"]) & set(keys(service(name), 4)), name  # the anchor's values stand
    for name in ("backend", "node-standin", "backend-smoke", "smoke"):
        assert entry(service(name), "read_only", 4) == "    read_only: true\n", name
    for name in ("node-standin", "smoke"):
        assert entry(service(name), "image", 4) == PYTHON, name
        assert entry(service(name), "user", 4) == '    user: "65534:65534"\n', name
    words = set(re.findall(r"[a-z_]+", "\n".join(LINES)))
    assert not {"privileged", "cap_add"} & words


def test_the_smoke_network_has_no_way_out_and_every_smoke_service_is_on_it_alone():
    assert block("networks:", 0) == "  smoke:\n    internal: true\n"
    # The named volumes exactly. `data` has no options and smoke-data lives in memory; neither
    # can become a bind of a host path through driver_opts.
    assert block("volumes:", 0) == (
        "  data:\n  smoke-data:\n    driver_opts:\n      type: tmpfs\n      device: tmpfs\n      o: size=16m\n")
    for name in SMOKE:
        lines = service(name)
        assert entry(lines, "networks", 4) == "    networks:\n      - smoke\n", name
        assert not re.search(r"^    (ports|expose|network_mode|extra_hosts):", lines, re.M), name
    for name in ("backend", "web"):
        assert "networks:" not in service(name)


def test_each_smoke_service_waits_for_smoke_services_only():
    """Were smoke to wait for backend, the smoke command would start the live writer."""
    assert {name: depends(service(name)) for name in SMOKE} == NEEDS
    assert depends(service("backend")) == depends(service("web")) == set()
    assert entry(service("backend-smoke"), "depends_on", 4) == (
        "    depends_on:\n      node-standin:\n        condition: service_healthy\n")
    assert entry(service("smoke"), "depends_on", 4) == (
        "    depends_on:\n      backend-smoke:\n        condition: service_completed_successfully\n"
        "      web-smoke:\n        condition: service_healthy\n")
    # the reader reads both forms
    assert depends("    depends_on:\n      - backend\n      - web-smoke\n    networks:\n") == {"backend", "web-smoke"}
    assert depends("    depends_on:\n      backend:\n        condition: service_started\n") == {"backend"}


def test_every_service_has_exactly_its_volumes_environment_and_command():
    """A docker socket in node-standin (it could start a container with a route out) or the
    host's root in web-smoke fails here."""
    assert sorted(VOLUMES) == sorted(ENVIRONMENT) == sorted(COMMAND) == sorted(services())
    for name in services():
        lines = service(name)
        assert entry(lines, "volumes", 4) == "    volumes:\n" + "".join(f"      - {v}\n" for v in VOLUMES[name]), name
        assert entry(lines, "environment", 4) == ENVIRONMENT[name], name
        assert entry(lines, "command", 4) == COMMAND[name], name


def test_the_backend_reads_the_local_node_on_host_networking_and_the_smoke_does_not():
    """The writer's default node is the subtensor node's RPC on the same machine, so it runs on the host's network
    and publishes no port; no smoke service is on host networking (they stay on the network smoke, no way out)."""
    backend = service("backend")
    assert entry(backend, "network_mode", 4) == "    network_mode: host\n"
    assert entry(backend, "command", 4) == ""  # the image's entrypoint without --once: the loop
    assert not re.search(r"^    (ports|expose|networks|extra_hosts):", backend, re.M)
    assert [line for line in LINES if "network_mode" in line] == ["    network_mode: host"]
    for name in SMOKE:
        assert entry(service(name), "network_mode", 4) == "", name


HEALTHCHECK_BOUND = 300  # seconds: the latest dtaostats.json may be this old while the writer counts as alive


def test_the_backend_healthcheck_means_the_writer_is_alive_and_it_stops_after_the_block_in_progress():
    assert entry(service("backend"), "healthcheck", 4) == (
        "    healthcheck:\n"
        '      test: ["CMD", "python", "-c", "import os, sys, time; sys.exit(time.time() - '
        f"os.path.getmtime('/data/dtaostats.json') > {HEALTHCHECK_BOUND})\"]\n"
        "      interval: 60s\n      timeout: 10s\n      start_period: 300s\n      retries: 3\n")
    assert entry(service("backend"), "stop_grace_period", 4) == "    stop_grace_period: 90s\n"


def test_the_image_runs_as_a_normal_user_with_the_package_only():
    dockerfile = (REPO / "Dockerfile").read_text().splitlines()
    assert dockerfile[-2:] == ["USER dtaostats", 'ENTRYPOINT ["python", "-m", "dtaostats"]']
    assert [line for line in dockerfile if line.startswith("COPY")] == ["COPY dtaostats/ dtaostats/"]


def test_backend_smoke_reads_the_stand_in_never_the_live_node():
    lines = service("backend-smoke")
    assert entry(lines, "environment", 4) == (
        '    environment:\n      NODE_URL: http://node-standin:8765\n      REQUEST_SPACING: "2.0"\n')
    assert f'    command: ["--once", "--selfcheck-netuid", "{SELFCHECK_NETUID}"]\n' in lines
    assert "      - smoke-data:/data\n" in lines and "      - smoke-data:/srv/data:ro\n" in service("web-smoke")
    assert HOST not in "".join(service(name) for name in SMOKE)
    assert '    command: ["python", "-m", "tests.golden_node", "8765", "0.0.0.0"]\n' in service("node-standin")
    assert inspect.signature(golden_node.serve).parameters["host"].default == "127.0.0.1"  # the README's run


def test_the_smoke_checks_the_golden_test_pins_and_the_readme_has_its_commands():
    lines = service("smoke")
    assert '    command: ["python", "-m", "tests.stack_smoke", "http://web-smoke:8080"]\n' in lines
    assert (stack_smoke.GOLDEN_JSON_SHA256, stack_smoke.GOLDEN_CSV_SHA256) == (
        test_main.GOLDEN_JSON_SHA256, test_main.GOLDEN_CSV_SHA256)
    readme = (REPO / "README.md").read_text()
    assert SMOKE_CONTEXT in readme and SMOKE_UP in readme and SMOKE_DOWN in readme


# The smoke's check, on the golden run's files as backend-smoke serves them.
SERVED_CLOCK = {"time": 1_796_200_000.5, "http_seconds": 0.021, "wall_seconds": 18.043}  # a real run's
NOW = SERVED_CLOCK["time"] + 60.0  # the smoke's own clock, a minute after the write
HEALTH = (200, None, b"ok\n")
MISSING = object()
PINNED = object()  # stands for [the whole pinned document]


@pytest.fixture(scope="module")
def golden(tmp_path_factory):
    return test_main.golden_run(tmp_path_factory.mktemp("golden"))[0]


def served(golden, **change):
    """The golden JSON with a real run's clock values, then `change` on them (a value, or MISSING to drop the key).
    NaN and Infinity are written as json.dumps writes them by default."""
    doc = json.loads(golden["dtaostats.json"])
    doc["time"] = SERVED_CLOCK["time"]
    doc["meta"].update(http_seconds=SERVED_CLOCK["http_seconds"], wall_seconds=SERVED_CLOCK["wall_seconds"])
    for key, value in change.items():
        where = doc if key == "time" else doc["meta"]
        if value is MISSING:
            del where[key]
        else:
            where[key] = [json.loads(golden["dtaostats.json"])] if value is PINNED else value
    return json.dumps(doc).encode()


def failed(golden, json_body, health=HEALTH, json_source="folder", csv_body=None):
    csv = (200, "folder", golden["dtaostats.csv"] if csv_body is None else csv_body)
    results = stack_smoke.check(health, (200, json_source, json_body), csv, now=NOW)
    return [name for name, passed, _ in results if not passed]


def test_the_smoke_check_passes_on_the_golden_files_with_a_real_runs_clock(golden):
    body = served(golden)
    assert json.dumps(json.loads(body), allow_nan=False).encode() == body  # the writer's serialization
    assert failed(golden, body) == []
    assert stack_smoke.golden_clock(body)[1] == SERVED_CLOCK
    assert GOLDEN_CLOCK == {"time": WRITE_TIME, "http_seconds": 0.0, "wall_seconds": 18.0}
    assert stack_smoke.WALL_SECONDS == (18.0, 600.0)


def test_the_smoke_check_fails_on_any_other_difference(golden):
    body, pin, clock = served(golden), "dtaostats.json = pin with the golden clock", "the run's own clock"
    assert failed(golden, body, health=(502, None, b"")) == ["healthz"]
    assert failed(golden, body, json_source="sample") == ["dtaostats.json from the folder"]
    assert failed(golden, body, csv_body=golden["dtaostats.csv"].replace(b"\n", b"\r\n", 1)) == ["dtaostats.csv = pin"]
    assert failed(golden, body.replace(b'"block": 9631888', b'"block": 9631889', 1)) == [pin]
    assert failed(golden, body.replace(b", ", b",", 1)) == [pin, clock]  # not the writer's serialization
    for not_the_writers in (b"<html></html>", b"[]", b'{"time": 1796200000.5}', b"\xff"):
        assert failed(golden, not_the_writers) == [pin, clock], not_the_writers


def run_main(golden, monkeypatch, capsys, json_body):
    """stack_smoke.main on these answers, with the default `now` and the clock fixed at NOW: (exit, printed lines)."""
    answers = {"/healthz": HEALTH, "/dtaostats.json": (200, "folder", json_body),
               "/dtaostats.csv": (200, "folder", golden["dtaostats.csv"])}
    monkeypatch.setattr(stack_smoke, "get", lambda base, path: answers[path])
    monkeypatch.setattr(stack_smoke.time, "time", lambda: NOW)
    code = stack_smoke.main(["stack_smoke", "http://web-smoke:8080"])
    return code, capsys.readouterr().out.splitlines()


def test_main_passes_a_real_runs_files_with_the_default_clock(golden, monkeypatch, capsys):
    code, out = run_main(golden, monkeypatch, capsys, served(golden))
    assert (code, out[-1]) == (0, "SMOKE PASS")
    assert all(line.startswith("ok   ") for line in out[:-1]) and len(out) == 7, out
    assert f"ok   the run's own clock: served {SERVED_CLOCK}" in out


NOT_READ = "not read"  # golden_clock found no writer's JSON: the pin line fails too
# The 12 served clock values an earlier check passed, then the 5 that ended in a traceback there;
# each with the clock line it must print (the smoke's clock fixed at NOW), so each trips its own bound.
BAD_CLOCKS = [
    ("time", None, "time None is not a finite float"),
    ("time", "2026-12-02", "time '2026-12-02' is not a finite float"),
    ("time", 0, "time 0 is not a finite float"),
    ("time", WRITE_TIME - 86_400, "time 1796100523.25 is not in (1796186923.25, the smoke's clock 1796200060.500]"),
    ("time", True, "time True is not a finite float"),
    ("http_seconds", -5.0, "http_seconds -5.0 is not in [0, wall_seconds]"),
    ("http_seconds", 20.0, "http_seconds 20.0 is not in [0, wall_seconds]"),
    ("http_seconds", None, "http_seconds None is not a finite float"),
    ("http_seconds", {"sn999": {"price": 1.0, "tao_in": 5}},
     "http_seconds {'sn999': {'price': 1.0, 'tao_in': 5}} is not a finite float"),
    ("time", PINNED, "time [{'time': 1796186923.25, 'block': 963188 is not a finite float"),  # cut at 40 characters
    ("wall_seconds", 1e12, "wall_seconds 1000000000000.0 is not in [18.0, 600.0]"),
    ("wall_seconds", 18, "wall_seconds 18 is not a finite float"),
    ("wall_seconds", None, "wall_seconds None is not a finite float"),
    ("wall_seconds", "18.5", "wall_seconds '18.5' is not a finite float"),
    ("time", math.nan, NOT_READ),
    ("wall_seconds", math.inf, NOT_READ),
    ("http_seconds", MISSING, NOT_READ),
]


@pytest.mark.parametrize("key, value, why", BAD_CLOCKS, ids=[
    f"{k}={'[the pinned doc]' if v is PINNED else 'missing' if v is MISSING else repr(v)}" for k, v, _ in BAD_CLOCKS])
def test_a_clock_value_no_real_run_writes_is_a_fail_line_and_exit_1(golden, monkeypatch, capsys, key, value, why):
    code, out = run_main(golden, monkeypatch, capsys, served(golden, **{key: value}))
    assert (code, out[-1]) == (1, "SMOKE FAIL")
    pin = ("FAIL dtaostats.json = pin with the golden clock: sha12 none (not the writer's JSON) "
           f"pin {GOLDEN_JSON_SHA256[:12]}")
    assert [line for line in out if line.startswith("FAIL ")] == [pin] * (why == NOT_READ) + [
        f"FAIL the run's own clock: {why}"]


@pytest.mark.parametrize("change, ok", [
    ({"wall_seconds": 18.0}, True), ({"wall_seconds": 600.0}, True),
    ({"wall_seconds": 17.999}, False), ({"wall_seconds": 600.001}, False), ({"wall_seconds": True}, False),
    ({"http_seconds": 0.0}, True), ({"http_seconds": 18.043}, True), ({"http_seconds": 18.044}, False),
    ({"time": WRITE_TIME}, False), ({"time": WRITE_TIME + 0.001}, True),
    ({"time": NOW}, True), ({"time": NOW + 0.001}, False),
])
def test_the_run_s_own_clock_at_its_bounds(golden, change, ok):
    assert failed(golden, served(golden, **change)) == ([] if ok else ["the run's own clock"])

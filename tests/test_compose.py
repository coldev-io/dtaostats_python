"""docker-compose.yml, the one stack (cm C0037 item 3): the writer and P1's page on one shared volume, and an offline
stack smoke. Read as text (standard library only, no docker): comments are dropped, a block is the lines under
`name:` that are deeper than it.
"""

import inspect
import json
import re
from pathlib import Path

from . import golden_node, stack_smoke, test_main
from .fakes import GOLDEN_CLOCK, SELFCHECK_NETUID
from .test_network import HOST

REPO = Path(__file__).resolve().parents[1]
TEXT = (REPO / "docker-compose.yml").read_text()
# full-line comments out, and inline " # ..." comments (the context's ".git#<sha>" has no space before "#")
LINES = ["" if line.lstrip().startswith("#") else re.sub(r"\s+#\s.*$", "", line) for line in TEXT.splitlines()]
SMOKE = ("node-standin", "backend-smoke", "web-smoke", "smoke")
CONTEXT = re.compile(r'    context: "\$\{P1_CONTEXT-https://github\.com/coldev-io/dtaostats_frontend\.git#[0-9a-f]{40}\}"')
SMOKE_UP = ("P1_CONTEXT=../dtaostats_frontend docker compose -p coldev-p2-smoke --profile smoke up --build "
            "--exit-code-from smoke smoke")
SMOKE_DOWN = "docker compose -p coldev-p2-smoke --profile smoke down -v"


def block(header, depth):
    """The lines under `header` (at this depth) that are deeper than it, as text, comments out."""
    start = LINES.index(" " * depth + header)
    lines = []
    for line in LINES[start + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= depth:
            break
        lines.append(line)
    return "\n".join(lines).strip("\n") + "\n"


def service(name):
    return block(name + ":", 2)


def services():
    return re.findall(r"^  ([a-z-]+):$", block("services:", 0), re.M)


def test_a_plain_up_starts_the_writer_and_the_page_and_nothing_of_the_smoke():
    assert services() == ["backend", "web", *SMOKE]
    assert [name for name in services() if "    profiles:" not in service(name)] == ["backend", "web"]
    assert all('    profiles: ["smoke"]\n' in service(name) for name in SMOKE)


def test_web_is_p1s_image_from_p1s_repo_at_a_full_sha_with_the_sibling_clone_override():
    assert [line for line in LINES if "P1_CONTEXT" in line] == [line for line in LINES if CONTEXT.fullmatch(line)]
    assert len([line for line in LINES if CONTEXT.fullmatch(line)]) == 1
    assert "PROVISIONAL" in TEXT.split("    context:")[0].rsplit("x-web:", 1)[1]  # the freeze note, just above
    assert block("build:", 2) == [line for line in LINES if CONTEXT.fullmatch(line)][0] + "\n"


def test_web_serves_the_writers_volume_read_only_and_asks_no_other_server():
    web = service("web")
    assert web.startswith("    <<: *web\n")
    assert re.search(r"^    volumes:\n      - data:/srv/data:ro\n(?!      )", web, re.M)
    assert "      - data:/data\n" in service("backend")
    assert "DATA_URL" not in "\n".join(LINES)  # no DATA_URL in any service: the page reads the writer's files only
    assert '    ports:\n      - "${PORT:-8080}:8080"\n' in web
    assert "    restart: unless-stopped\n" in web


def test_web_has_p1s_runtime_hardening():
    hardening = block("x-web: &web", 0)
    for part in ("  read_only: true\n", "  tmpfs:\n    - /tmp:size=64m\n", "  cap_drop:\n    - ALL\n",
                 "  security_opt:\n    - no-new-privileges:true\n",
                 '    test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]\n'):
        assert part in hardening, part
    assert service("web-smoke").startswith("    <<: *web\n")


def test_the_smoke_network_has_no_way_out_and_every_smoke_service_is_on_it_alone():
    assert block("networks:", 0) == "  smoke:\n    internal: true\n"
    for name in SMOKE:
        lines = service(name)
        assert re.search(r"^    networks:\n      - smoke\n(?!      )", lines, re.M), name
        assert not re.search(r"^    (ports|expose|network_mode|extra_hosts):", lines, re.M), name
        needs = re.findall(r"^      ([a-z-]+):$", lines.split("    depends_on:\n")[1]) if "depends_on" in lines else []
        assert set(needs) <= set(SMOKE), name  # never the writer that reads the live node, never the published web
    for name in ("backend", "web"):
        assert "networks:" not in service(name)


def test_backend_smoke_reads_the_stand_in_never_the_live_node():
    lines = service("backend-smoke")
    assert "    environment:\n      NODE_URL: http://node-standin:8765\n" in lines
    assert f'    command: ["--once", "--selfcheck-netuid", "{SELFCHECK_NETUID}"]\n' in lines
    assert "      - smoke-data:/data\n" in lines and "      - smoke-data:/srv/data:ro\n" in service("web-smoke")
    assert HOST not in "".join(service(name) for name in SMOKE)
    assert '    command: ["python", "-m", "tests.golden_node", "8765", "0.0.0.0"]\n' in service("node-standin")
    assert inspect.signature(golden_node.serve).parameters["host"].default == "127.0.0.1"  # the README's run


def test_the_smoke_waits_for_the_writer_and_checks_the_golden_test_pins():
    lines = service("smoke")
    assert '    command: ["python", "-m", "tests.stack_smoke", "http://web-smoke:8080"]\n' in lines
    assert ("    depends_on:\n      backend-smoke:\n        condition: service_completed_successfully\n"
            "      web-smoke:\n        condition: service_healthy\n") in lines
    assert (stack_smoke.GOLDEN_JSON_SHA256, stack_smoke.GOLDEN_CSV_SHA256) == (
        test_main.GOLDEN_JSON_SHA256, test_main.GOLDEN_CSV_SHA256)
    readme = (REPO / "README.md").read_text()
    assert SMOKE_UP in readme and SMOKE_DOWN in readme


def served(tmp_path):
    """The golden run's two files as backend-smoke would serve them: its own clock values in the JSON."""
    files, _ = test_main.golden_run(tmp_path)
    doc = json.loads(files["dtaostats.json"])
    doc["time"] = 1_796_200_000.5
    doc["meta"].update(http_seconds=0.021, wall_seconds=16.043)
    return json.dumps(doc, allow_nan=False).encode(), files["dtaostats.csv"]


def test_the_smoke_check_passes_on_the_golden_files_with_a_real_runs_clock(tmp_path):
    body, csv_body = served(tmp_path)
    results = stack_smoke.check((200, None, b"ok\n"), (200, "folder", body), (200, "folder", csv_body))
    assert [ok for _, ok, _ in results] == [True] * 6
    assert stack_smoke.golden_clock(body)[1] == {"time": 1_796_200_000.5, "http_seconds": 0.021,
                                                 "wall_seconds": 16.043}
    assert GOLDEN_CLOCK["wall_seconds"] == 16.0


def test_the_smoke_check_fails_on_any_other_difference(tmp_path):
    body, csv_body = served(tmp_path)
    ok = (200, "folder")

    def failed(health=(200, None, b"ok\n"), json_answer=(*ok, body), csv_answer=(*ok, csv_body)):
        return [name for name, passed, _ in stack_smoke.check(health, json_answer, csv_answer) if not passed]

    assert failed() == []
    assert failed(health=(502, None, b"")) == ["healthz"]
    assert failed(json_answer=(200, "sample", body)) == ["dtaostats.json from the folder"]
    assert failed(csv_answer=(*ok, csv_body.replace(b"\n", b"\r\n", 1))) == ["dtaostats.csv = pin"]
    assert failed(json_answer=(*ok, body.replace(b'"block": 9631888', b'"block": 9631889', 1))) == [
        "dtaostats.json = pin with the golden clock"]
    assert failed(json_answer=(*ok, body.replace(b", ", b",", 1))) == [
        "dtaostats.json = pin with the golden clock", "the run's own clock"]  # not the writer's serialization
    unpaced = json.loads(body)
    unpaced["meta"]["wall_seconds"] = 3.5
    assert failed(json_answer=(*ok, json.dumps(unpaced).encode())) == ["the run's own clock"]

"""web/, the page's build context: the frontend at its final commit, vendored byte for byte, so the page builds
with no network but its base image. Only what the frontend's image is built from is here: its Dockerfile and
.dockerignore, and the three folders that .dockerignore lets in. The frontend's own compose file is not, so no second
compose file names a data source.
"""

import hashlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "web"
SOURCE = "4bd732b8300c820d1cb486bc97460448a1f6efd9"  # the frontend's final commit (README, Running)
# `git ls-tree -r <SOURCE> -- Dockerfile .dockerignore nginx site sample` in the frontend's repo: blob id, path
TREE = [
    ("5553d539424d2087af772c609549785641027b61", ".dockerignore"),
    ("b09c90e957024e9ca796c315df85f9aa9b9bf3ce", "Dockerfile"),
    ("4a034b13b7a5d4d483614e97d003d2a65cd962fb", "nginx/data-source.envsh"),
    ("e9afb615fbf826c1c9641f346f641baf2431086a", "nginx/nginx.conf"),
    ("42aad61917d336405702feb17f3e69ca3a3fddae", "nginx/site.conf.template"),
    ("2ebd5117b59e793ca4eecd361cc5b001efd0f681", "nginx/start-line.sh"),
    ("3c1b9357fdb1831213a78ba7a27c692ed867d432", "sample/dtaostats.csv"),
    ("7aa0ef696cb35c5564e851ee1d1fc789caa8c78e", "sample/dtaostats.json"),
    ("d9fbad93585ae5076a55b4c9c689fbc4f043ad92", "site/index.html"),
    ("5ce3eee86fba002fb2e8705aebca73bc3a7cc7e7", "site/js/columns.js"),
    ("3adcbfa18499c62c5fb801662cc2d3326a2bbbdd", "site/js/derive.js"),
    ("a706e1b5439b865d48578f9282d91db83c456b77", "site/js/format.js"),
    ("32b9210825089c6d49b6d1a019d5b4d9ef2791c4", "site/js/load.js"),
    ("9ea746c3cb07ac400ee60518dc666d88e272ecb9", "site/js/main.js"),
    ("0b894c9bde9c04dd6bda17e6765c9e8f38501857", "site/js/status.js"),
    ("0f27ae667ad51adc2bb32ed9e6d7df3460cf2b10", "site/js/table.js"),
    ("9740565649c9a3868dc2c34dad1f063732e26597", "site/style.css"),
]


def blob_id(data):
    """The id git gives these bytes (git hash-object)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def test_web_holds_exactly_the_frontends_build_files_byte_for_byte():
    found = sorted(path.relative_to(WEB).as_posix() for path in WEB.rglob("*") if path.is_file())
    assert found == sorted(path for _, path in TREE)
    for blob, path in TREE:
        assert blob_id((WEB / path).read_bytes()) == blob, path


def test_the_build_takes_the_three_folders_only_and_compose_builds_web_by_default():
    assert (WEB / ".dockerignore").read_text().splitlines()[1:] == ["*", "!nginx", "!site", "!sample"]
    assert '    context: "${P1_CONTEXT-./web}"\n' in (REPO / "docker-compose.yml").read_text()
    assert not [path for path in WEB.rglob("*") if "compose" in path.name]


def test_the_readme_names_the_source_commit():
    assert SOURCE[:12] in (REPO / "README.md").read_text()

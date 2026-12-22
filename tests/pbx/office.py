"""Runs a real Asterisk with the project's own configuration, on free ports, for the tests."""

import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from officeit.adapters.asterisk import Pbx, Spool, asterisk_api
from officeit.core.calls import Call
from officeit.core.company import Company, Person
from officeit.fakes.sip import HOST, Phone, tone
from officeit.pbx import PbxOptions, Trunk

ROOT = Path(__file__).parents[2]
TONES = {"greeting": 400, "menu": 600, "busy": 800, "closed": 1000}
ARI_PASSWORD = "test-ari-password"
ROUTE_TOKEN = "test-route-token"
PROVIDER_HOST = "127.0.0.2"  # Asterisk tells the provider from the phones by address


@dataclass
class Office:
    pbx: Pbx
    spool: Spool
    recordings: Path
    server: tuple[str, int]
    provider: Phone
    owners: dict[str, str]  # client number -> the answer of the routing service
    company: Company
    _phones: list[Phone] = field(default_factory=list)

    def phone(self, extension: str, **behaviour: float | None) -> Phone:
        """A registered desk phone."""
        password = self.pbx.password(extension)
        phone = Phone(self.server, extension, password, **behaviour)  # type: ignore[arg-type]
        self._phones.append(phone)
        assert phone.register() == 200
        self.wait(lambda: self.pbx.online()[extension])
        return phone

    def next_call(self, timeout_s: float = 10) -> Call:
        """The call that the PBX hands over next."""
        self.wait(lambda: bool(self.spool.files()), timeout_s)
        path = self.spool.files()[0]
        call = self.spool.read(path)
        path.unlink()
        return call

    def wait(self, condition: object, timeout_s: float = 10) -> None:
        deadline = time.monotonic() + timeout_s
        while not condition():  # type: ignore[operator]
            if time.monotonic() > deadline:
                raise AssertionError(f"nothing happened within {timeout_s} s")
            time.sleep(0.1)

    def hang_up_all(self) -> None:
        while self._phones:
            self._phones.pop().close()
        for path in self.spool.files():
            path.unlink()


@contextmanager
def running_office(folder: Path, company: Company, staff: tuple[Person, ...]) -> Iterator[Office]:
    sip_port, http_port = _free_port(socket.SOCK_DGRAM), _free_port(socket.SOCK_STREAM)
    owners: dict[str, str] = {}
    provider = Phone((HOST, sip_port), host=PROVIDER_HOST)
    with _routing_service(owners) as route_url:
        etc, spool, recordings, sounds = (folder / name for name in ("etc", "in", "rec", "sounds"))
        for path in (spool, recordings, sounds):
            path.mkdir(parents=True)
        shutil.copytree(ROOT / "pbx" / "etc", etc)
        (etc / "office").mkdir()
        _localise(etc, folder, sip_port, http_port)
        for name, pitch in TONES.items():
            (sounds / f"{name}.alaw").write_bytes(tone(pitch, 0.8))
        options = PbxOptions(
            trunk=Trunk(PROVIDER_HOST, provider.port),
            route_url=route_url,
            route_token=ROUTE_TOKEN,
            spool_dir=spool,
            recordings_dir=recordings,
            sounds_dir=sounds,
        )
        api = asterisk_api(f"http://{HOST}:{http_port}", ARI_PASSWORD)
        pbx = Pbx(api, etc / "office", folder / "phones.json", options)
        log = (folder / "asterisk.log").open("w", encoding="utf-8")
        process = subprocess.Popen(
            ["asterisk", "-f", "-C", str(etc / "asterisk.conf")], stdout=log, stderr=log
        )
        try:
            _until_ready(http_port, process)
            pbx.deploy(company, staff)
            server = (HOST, sip_port)
            yield Office(pbx, Spool(spool), recordings, server, provider, owners, company)
        finally:
            api.close()
            process.terminate()
            process.wait(timeout=10)
            log.close()
            provider.close()


def _localise(etc: Path, folder: Path, sip_port: int, http_port: int) -> None:
    """Point the shipped configuration at a private folder and free ports."""
    state = folder / "state"
    state.mkdir()
    modules = next(Path("/usr/lib").glob("*/asterisk/modules"))
    directories = {
        "astetcdir": etc, "astmoddir": modules, "astvarlibdir": "/usr/share/asterisk",
        "astdbdir": state, "astkeydir": state, "astdatadir": "/usr/share/asterisk",
        "astagidir": state, "astspooldir": state, "astrundir": state, "astlogdir": state,
    }  # fmt: skip
    lines = "\n".join(f"{name} => {path}" for name, path in directories.items())
    main = etc / "asterisk.conf"
    main.write_text(f"[directories]\n{lines}\n\n{main.read_text()}")
    _replace(etc / "http.conf", "bindport = 8832", f"bindport = {http_port}")
    # What the image's entrypoint writes when the container starts.
    for name in ("pjsip.conf", "ari.conf"):
        _replace(etc / name, "/run/officeit/", f"{state}/")
    bind = f"[transport]\ntype = transport\nprotocol = udp\nbind = {HOST}:{sip_port}\n"
    (state / "transport.conf").write_text(bind)
    (state / "ari.conf").write_text(f"[officeit]\ntype = user\npassword = {ARI_PASSWORD}\n")


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def _until_ready(http_port: int, process: "subprocess.Popen[bytes]") -> None:
    """Wait for the REST interface: the web server answers 404 for it while modules load."""
    url = f"http://{HOST}:{http_port}/ari/asterisk/info"
    for _ in range(100):
        assert process.poll() is None, "Asterisk stopped while starting"
        try:
            if httpx.get(url, auth=("officeit", ARI_PASSWORD)).is_success:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    raise AssertionError("Asterisk did not start")


@contextmanager
def _routing_service(owners: dict[str, str]) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = parse_qs(urlparse(self.path).query)
            known = query.get("token") == [ROUTE_TOKEN]
            body = owners.get(query.get("client", [""])[0], "") if known else "wrong token"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer((HOST, 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{HOST}:{server.server_port}/pbx/route"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _free_port(kind: socket.SocketKind) -> int:
    with socket.socket(socket.AF_INET, kind) as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])

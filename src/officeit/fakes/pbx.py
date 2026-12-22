"""Asterisk's REST interface as far as the integration uses it, for runs without a PBX."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI


@dataclass
class FakePbx:
    office_dir: Path
    mode: str = ""
    reloaded: list[str] = field(default_factory=list)

    def app(self) -> FastAPI:
        app = FastAPI(title="PBX stand-in", openapi_url=None)
        app.add_api_route("/ari/asterisk/modules/{name}", self._reload, methods=["PUT"])
        app.add_api_route("/ari/asterisk/variable", self._set, methods=["POST"])
        app.add_api_route("/ari/endpoints/PJSIP", self._endpoints, methods=["GET"])
        return app

    def extensions(self) -> list[str]:
        """The phones in the configuration that was written last."""
        path = self.office_dir / "pjsip.conf"
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return re.findall(r"^\[(\d{3})\]\(phone\)$", text, re.MULTILINE)

    def _reload(self, name: str) -> None:
        self.reloaded.append(name)

    def _set(self, variable: str, value: str) -> None:
        if variable == "OFFICE_MODE":
            self.mode = value

    def _endpoints(self) -> list[dict[str, str]]:
        return [{"resource": number, "state": "online"} for number in self.extensions()]

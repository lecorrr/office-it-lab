"""Writes the website form as a scenario for Make, with the same names as in the company's files.

Run it after a change: uv run python makecom/build_scenario.py
For a real workspace: uv run python makecom/build_scenario.py --folder ID --manager EMAIL
--out out/lead-form.json, where ID is the contacts folder's in the list that `officeit crm folders`
prints, and EMAIL belongs to the NetHunt user who takes new leads.
"""

import argparse
import json
from pathlib import Path
from typing import Any

from officeit.adapters.nethunt import BASE_URL
from officeit.company import load_company
from officeit.fakes.nethunt import folder_id

ROOT = Path(__file__).parents[1]
OUT = ROOT / "makecom" / "lead-form.blueprint.json"
CRM = load_company(ROOT / "company").crm

# A quote, a backslash or a line break typed into the form would break the JSON sent to NetHunt,
# and none of Make's functions escapes them.
UNSAFE = r'"/[\x00-\x1f\x22\x5c]+/g"'
TYPED_PHONE = r'replace(ifempty(1.phone; "-"); "/[\s().-]+/g"; emptystring)'
COMPLETE = r"^(\+?380\d{9}|0\d{9}|\+[1-9]\d{7,14}) \S"
ERROR = "Вкажіть ім'я та телефон повністю, наприклад 067 123 45 67"


def value(expression: str) -> str:
    return "{{" + expression + "}}"


def module(
    number: int, kind: str, name: str, x: int, y: int, version: int = 1, **more: Any
) -> dict[str, Any]:
    more.setdefault("parameters", {})
    more.setdefault("mapper", {})
    designer = {"x": x, "y": y, "name": name}
    return {
        "id": number,
        "module": kind,
        "version": version,
        **more,
        "metadata": {"designer": designer},
    }


def condition(name: str, text: str, pattern: str, *, matches: bool) -> dict[str, Any]:
    operator = "text:pattern" if matches else "text:notpattern"
    return {"name": name, "conditions": [[{"a": text, "o": operator, "b": pattern}]]}


def complete(*, matches: bool) -> dict[str, Any]:
    name = "Заявка повна" if matches else "Чогось бракує"
    return condition(name, "{{2.typed}} {{2.name}}", COMPLETE, matches=matches)


def known(*, matches: bool) -> dict[str, Any]:
    name = "Контакт уже є" if matches else "Контакту ще немає"
    return condition(name, "id:{{5.data.records[].id}}", r"^id:\S", matches=matches)


def nethunt(
    number: int,
    name: str,
    x: int,
    y: int,
    path: str,
    body: dict[str, Any],
    query: dict[str, str] | None = None,
    **more: Any,
) -> dict[str, Any]:
    """A request that Make stores and repeats when NetHunt does not answer it."""
    mapper: dict[str, Any] = {
        "url": f"{BASE_URL}/folders/{{{{2.folder}}}}/records{path}",
        "serializeUrl": False,
        "method": "post",
        "headers": [],
        "qs": [{"name": key, "value": text} for key, text in (query or {}).items()],
        "bodyType": "raw",
        "contentType": "application/json",
        "data": json.dumps(body, ensure_ascii=False),
        "parseResponse": True,
        "timeout": "",
        "shareCookies": False,
        "ca": "",
        "rejectUnauthorized": True,
        "followRedirect": True,
        "useQuerystring": False,
        "gzip": True,
        "useMtls": False,
        "followAllRedirects": False,
    }
    parameters = {"auth": None, "handleErrors": True, "useNewZLibDeCompress": True}
    again = module(number + 20, "builtin:Break", "Try again later", x, y + 150,
                   mapper={"count": "3", "retry": True, "interval": "15"})  # fmt: skip
    return module(number, "http:ActionSendDataAPIKeyAuth", name, x, y, 3,
                  parameters=parameters, mapper=mapper, onerror=[again], **more)  # fmt: skip


def comment(number: int, name: str, x: int, y: int, record: str, **more: Any) -> dict[str, Any]:
    body = {"text": "Заявка з сайту: {{2.message}}"}
    return nethunt(number, name, x, y, f"/{record}/timeline/comments", body, **more)


def respond(
    number: int, name: str, x: int, y: int, code: int, body: dict[str, Any], **more: Any
) -> dict[str, Any]:
    mapper = {
        "status": str(code),
        "body": json.dumps(body, ensure_ascii=False),
        "headers": [{"key": "Content-Type", "value": "application/json"}],
    }
    return module(number, "gateway:WebhookRespond", name, x, y, mapper=mapper, **more)


def router(number: int, name: str, x: int, y: int, *routes: list[dict[str, Any]]) -> dict[str, Any]:
    flows = [{"flow": flow} for flow in routes]
    return module(number, "builtin:BasicRouter", name, x, y, mapper=None, routes=flows)


def lead_form(folder: str, manager: str, title: str) -> dict[str, Any]:
    phone = CRM.field("contacts", "phone")
    fields = {
        title: "{{2.name}}",
        phone: "{{2.phone}}",
        CRM.field("contacts", "manager"): manager,
        CRM.field("contacts", "source"): "Сайт",
    }
    variables = {
        "folder": folder,
        "name": value(f"substring(trim(replace(ifempty(1.name; space); {UNSAFE}; space)); 0; 200)"),
        "typed": value(TYPED_PHONE),
        "phone": "+"
        + value(rf'replace(replace({TYPED_PHONE}; "/^0/"; "380"); "/^\+/"; emptystring)'),
        "message": value(
            f'substring(replace(ifempty(1.message; "без повідомлення"); {UNSAFE}; space); 0; 2000)'
        ),
    }
    clean = {
        "scope": "roundtrip",
        "variables": [{"name": key, "value": text} for key, text in variables.items()],
    }
    by_name = {"fieldKeys": "label"}
    flow = [
        module(1, "gateway:CustomWebHook", "Website form", 0, 300,
               parameters={"hook": None, "maxResults": 1}),
        module(2, "util:SetVariables", "Clean the lead", 300, 300, mapper=clean),
        router(3, "Is it complete", 600, 300, [
            respond(4, "Ask to correct", 900, 600, 422, {"errors": [ERROR]},
                    filter=complete(matches=False)),
        ], [
            nethunt(5, "Find the contact", 900, 0, "/filter", {"filter": {phone: "{{2.phone}}"}},
                    {**by_name, "limit": "1"}, filter=complete(matches=True)),
            router(6, "Is it known", 1200, 0, [
                comment(7, "Note the request", 1500, -300, "{{5.data.records[].id}}",
                        filter=known(matches=True)),
                respond(8, "Known client", 1800, -300, 200, {"status": "known"}),
            ], [
                nethunt(9, "Create the contact", 1500, 150, "", {"fields": fields}, by_name,
                        filter=known(matches=False)),
                comment(10, "Note the first request", 1800, 150, "{{9.data.id}}"),
                respond(11, "New client", 2100, 150, 201, {"status": "created"}),
            ]),
        ]),
    ]  # fmt: skip
    scenario = {
        "roundtrips": 1,
        "maxErrors": 3,
        "autoCommit": True,
        "autoCommitTriggerLast": True,
        "sequential": False,  # or a stored run would hold back every lead after it
        "confidential": False,
        "dataloss": False,
        "dlq": True,  # a run that broke off is stored, for "Try again later" to repeat
        "freshVariables": False,
    }
    metadata = {
        "instant": True,
        "version": 1,
        "scenario": scenario,
        "designer": {"orphans": []},
    }
    return {"name": "Заявка з сайту в NetHunt", "flow": flow, "metadata": metadata}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", default=folder_id("contacts"), help="id of the contacts folder")
    parser.add_argument("--manager", default="olena.kovalchuk@autolan.example")
    name = CRM.field("contacts", "title")
    parser.add_argument("--title", default=name, help="what the workspace calls a record's name")
    parser.add_argument("--out", type=Path, default=OUT)
    options = parser.parse_args()
    scenario = lead_form(options.folder, options.manager, options.title)
    text = json.dumps(scenario, ensure_ascii=False, indent=2) + "\n"
    options.out.parent.mkdir(parents=True, exist_ok=True)
    options.out.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()

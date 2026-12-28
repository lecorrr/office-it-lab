"""Writes the workflow files, so that ids, names and positions stay consistent.

Run it after a change: uv run python n8n/build_workflows.py
"""

import json
from pathlib import Path
from typing import Any

from officeit.company import load_company
from officeit.fakes.nethunt import folder_id

ROOT = Path(__file__).parents[1]
OUT = ROOT / "n8n" / "workflows"
CRM = load_company(ROOT / "company").crm

NETHUNT = {"netHuntApi": {"id": "NetHuntCredent01", "name": "NetHunt"}}
LEAD_TOKEN = {"httpHeaderAuth": {"id": "LeadFormToken001", "name": "Токен форми на сайті"}}
IF_OPTIONS = {"caseSensitive": True, "typeValidation": "strict", "version": 2}

# For a step that does no harm when it is done twice.
RETRY = {"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 5000}
# n8n keeps a wait of less than 65 seconds in its memory only, where a restart would end it.
RETRY_LEAD_AFTER_MIN = [2, 15, 60]

CHECK_LEAD = """
const body = $json.body ?? {};
const errors = [];
const name = String(body.name ?? '').trim().slice(0, 200);
if (!name) errors.push("Вкажіть ім'я");

let phone = String(body.phone ?? '').replace(/[\\s().-]/g, '');
if (/^380\\d{9}$/.test(phone)) phone = `+${phone}`;
if (/^0\\d{9}$/.test(phone)) phone = `+38${phone}`;
if (!/^\\+[1-9]\\d{7,14}$/.test(phone)) {
  errors.push('Вкажіть телефон повністю, наприклад 067 123 45 67');
}

const message = String(body.message ?? '').trim().slice(0, 2000);
return { json: { valid: errors.length === 0, errors, name, phone, message } };
""".strip()


def node(name: str, kind: str, version: float, x: int, y: int, **more: Any) -> dict[str, Any]:
    parameters = more.pop("parameters", {})
    identity = {"id": name.lower().replace(" ", "-"), "name": name, "type": kind}
    return {
        **identity,
        "typeVersion": version,
        "position": [x, y],
        "parameters": parameters,
        **more,
    }


def link(*names: str) -> dict[str, Any]:
    return {
        "main": [[{"node": name, "type": "main", "index": 0}] if name else [] for name in names]
    }


def condition(value: str) -> dict[str, Any]:
    operator = {"type": "boolean", "operation": "true", "singleValue": True}
    item = {"id": "is-true", "leftValue": value, "rightValue": "", "operator": operator}
    return {"conditions": {"options": IF_OPTIONS, "conditions": [item], "combinator": "and"}}


def workflow(
    key: str, name: str, nodes: list[dict[str, Any]], links: dict[str, Any]
) -> dict[str, Any]:
    settings = {
        "executionOrder": "v1",
        "timezone": CRM.time_zone,
        "saveDataSuccessExecution": "none",
    }
    return {"id": key, "name": name, "nodes": nodes, "connections": links, "settings": settings}


def telegram(name: str, x: int, y: int, text: str) -> dict[str, Any]:
    url = "={{ $env.OFFICEIT_TELEGRAM_URL }}/bot{{ $env.OFFICEIT_TELEGRAM_BOT_TOKEN }}/sendMessage"
    body = f"={{{{ JSON.stringify({{ chat_id: $env.OFFICEIT_TELEGRAM_CHAT_ID, text: {text} }}) }}}}"
    parameters = {"method": "POST", "url": url, "sendBody": True, "specifyBody": "json",
                  "jsonBody": body, "options": {}}  # fmt: skip
    return node(name, "n8n-nodes-base.httpRequest", 4.2, x, y, parameters=parameters, **RETRY)


def respond(name: str, x: int, y: int, code: int, body: str) -> dict[str, Any]:
    parameters = {"respondWith": "json", "responseBody": body, "options": {"responseCode": code}}
    return node(name, "n8n-nodes-base.respondToWebhook", 1.4, x, y, parameters=parameters)


def lead_form() -> dict[str, Any]:
    contacts = folder_id("contacts")
    phone, title = CRM.field("contacts", "phone"), CRM.field("contacts", "title")
    manager, source = CRM.field("contacts", "manager"), CRM.field("contacts", "source")
    lead = "$('Check the lead').first().json"
    message = f"({lead}.message || 'без повідомлення')"
    comment = f"={{{{ 'Заявка з сайту: ' + {message} }}}}"
    given_up = (
        f"'Заявка з сайту не потрапила в NetHunt: ' + {lead}.name + ', ' + {lead}.phone + ', '"
        f" + {message} + '\\n\\nПередзвоніть клієнту та внесіть його вручну.'"
        f" + ' Останній збій: ' + $json.error"
    )
    fields = [
        {"name": title, "value": f"={{{{ {lead}.name }}}}"},
        {"name": phone, "value": f"={{{{ {lead}.phone }}}}"},
        {"name": manager, "value": "olena.kovalchuk@autolan.example"},
        {"name": source, "value": "Сайт"},
    ]
    nethunt = "n8n-nodes-nethunt.netHunt"
    kept: dict[str, Any] = {"credentials": NETHUNT, "onError": "continueErrorOutput"}
    nodes = [
        node("Website form", "n8n-nodes-base.webhook", 2, 0, 0, webhookId="lead-form",
             credentials=LEAD_TOKEN, parameters={
                 "httpMethod": "POST", "path": "lead", "authentication": "headerAuth",
                 "responseMode": "responseNode", "options": {}}),
        node("Check the lead", "n8n-nodes-base.code", 2, 220, 0,
             parameters={"mode": "runOnceForEachItem", "jsCode": CHECK_LEAD}),
        node("Is it complete", "n8n-nodes-base.if", 2, 440, 0,
             parameters=condition("={{ $json.valid }}")),
        # No error output here. This node always gives an item, so n8n would send an empty one,
        # which means a new client, down the first output as well.
        node("Find the contact", nethunt, 1, 660, -120, credentials=NETHUNT, alwaysOutputData=True,
             onError="continueRegularOutput",
             parameters={"resource": "record", "operation": "find", "folderId": contacts,
                         "fieldName": phone, "value": f"={{{{ {lead}.phone }}}}", "limit": 1}),
        node("Is it known", "n8n-nodes-base.switch", 3.2, 880, -120, parameters={
            "rules": {"values": [
                {**condition("={{ Boolean($json.id) }}"), "renameOutput": True,
                 "outputKey": "known"},
                {**condition("={{ $json.isEmpty() }}"), "renameOutput": True, "outputKey": "new"},
            ]},
            "options": {"fallbackOutput": "extra", "renameFallbackOutput": "no answer"}}),
        node("Note the request", nethunt, 1, 1100, -240, **kept,
             parameters={"resource": "comment", "operation": "create", "folderId": contacts,
                         "recordId": "={{ $json.id }}", "text": comment}),
        respond("Known client", 1320, -240, 200, '{"status": "known"}'),
        node("Create the contact", nethunt, 1, 1100, 0, **kept,
             parameters={"resource": "record", "operation": "create", "folderId": contacts,
                         "fields": {"field": fields}}),
        node("Note the first request", nethunt, 1, 1320, 0, **kept,
             parameters={"resource": "comment", "operation": "create", "folderId": contacts,
                         "recordId": "={{ $json.id }}", "text": comment}),
        respond("New client", 1540, 0, 201, '{"status": "created"}'),
        respond("Ask to correct", 660, 140, 422, "={{ JSON.stringify({ errors: $json.errors }) }}"),
        node("Any tries left", "n8n-nodes-base.if", 2, 1540, 240,
             parameters=condition(f"={{{{ $runIndex < {len(RETRY_LEAD_AFTER_MIN)} }}}}")),
        # Only the first of these answers reaches the website.
        respond("Keep the lead", 1760, 160, 202, '{"status": "accepted"}'),
        node("Try again later", "n8n-nodes-base.wait", 1.1, 1980, 160,
             parameters={"resume": "timeInterval", "unit": "minutes",
                         "amount": f"={{{{ {RETRY_LEAD_AFTER_MIN}[$runIndex] }}}}"}),
        telegram("Tell the sales chat", 1760, 340, given_up),
    ]  # fmt: skip
    links = {
        "Website form": link("Check the lead"),
        "Check the lead": link("Is it complete"),
        "Is it complete": link("Find the contact", "Ask to correct"),
        "Find the contact": link("Is it known"),
        "Is it known": link("Note the request", "Create the contact", "Any tries left"),
        "Note the request": link("Known client", "Any tries left"),
        "Create the contact": link("Note the first request", "Any tries left"),
        "Note the first request": link("New client", "Any tries left"),
        "Any tries left": link("Keep the lead", "Tell the sales chat"),
        "Keep the lead": link("Try again later"),
        # Back to the search, since NetHunt may have saved the contact and not said so.
        "Try again later": link("Find the contact"),
    }
    return workflow("LeadFormToCrm001", "Заявка з сайту в NetHunt", nodes, links)


def morning_summary() -> dict[str, Any]:
    url = "={{ $env.OFFICEIT_URL }}/summary/{{ $env.OFFICEIT_HOOK_TOKEN }}"
    every_morning = {
        "rule": {"interval": [{"field": "cronExpression", "expression": "55 8 * * 1-5"}]}
    }
    nodes = [
        node("Weekdays 08:55", "n8n-nodes-base.scheduleTrigger", 1.2, 0, 0,
             parameters=every_morning),
        node("Run by hand", "n8n-nodes-base.manualTrigger", 1, 0, 180),
        node("Read the summary", "n8n-nodes-base.httpRequest", 4.2, 220, 0,
             parameters={"url": url, "options": {}}, **RETRY),
        node("Is anything wrong", "n8n-nodes-base.if", 2, 440, 0,
             parameters=condition("={{ $json.needsAttention }}")),
        telegram("Tell the administrator", 660, -80, "$json.text"),
    ]  # fmt: skip
    links = {
        "Weekdays 08:55": link("Read the summary"),
        "Run by hand": link("Read the summary"),
        "Read the summary": link("Is anything wrong"),
        "Is anything wrong": link("Tell the administrator", ""),
    }
    return workflow("MorningSummary01", "Ранковий підсумок адміністратору", nodes, links)


def new_deals() -> dict[str, Any]:
    title, name = CRM.field("deals", "title"), CRM.field("companies", "title")
    deal = "$('New deal').item.json.fields"
    text = f"'Нова угода: ' + {deal}['{title}'] + ' (' + $json.fields['{name}'] + ')'"
    # The deal comes with the id of its company, and people want the name.
    company = f"={{{{ $json.fields['{CRM.field('deals', 'company')}'] }}}}"
    hourly = {"item": [{"mode": "custom", "cronExpression": "0 9-18 * * 1-5"}]}
    nodes = [
        node("New deal", "n8n-nodes-nethunt.netHuntTrigger", 1, 0, 0, credentials=NETHUNT,
             parameters={"event": "recordCreated", "folderId": folder_id("deals"),
                         "pollTimes": hourly}),
        node("Get the company", "n8n-nodes-nethunt.netHunt", 1, 220, 0, credentials=NETHUNT,
             **RETRY, parameters={"resource": "record", "operation": "get",
                         "folderId": folder_id("companies"), "recordId": company}),
        telegram("Tell the sales chat", 440, 0, text),
    ]  # fmt: skip
    return workflow(
        "NewDealsNotice01",
        "Нові угоди в чат продажів",
        nodes,
        {"New deal": link("Get the company"), "Get the company": link("Tell the sales chat")},
    )


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for name, content in {
        "lead-form": lead_form(), "morning-summary": morning_summary(), "new-deals": new_deals(),
    }.items():  # fmt: skip
        text = json.dumps(content, ensure_ascii=False, indent=2) + "\n"
        (OUT / f"{name}.json").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()

"""Messages transport shared by the mini-SWE-agent adapters."""

import json
import hashlib
from jinja2 import Template, StrictUndefined

from minisweagent.exceptions import FormatError
from minisweagent.models.utils.actions_toolcall import BASH_TOOL, format_toolcall_observation_messages
from harness.gateway_retry import GatewayHTTPError, StreamProtocolError, GPT_RETRIES, receive_with_retries

STEPS = 1000
WALL = 12 * 60 * 60
MAX_TOKENS = 128000
BASH_TIMEOUT = 120
HISTORY_BYTES = 320000
SUBMIT = "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
EXPECTED = {"gpt-6.2-sol": "gpt-6.2-sol", "deepseek-v4.1-flash": "deepseek-v4.1-flash-1017",
            "deepseek-v4.1-flash-1017": "deepseek-v4.1-flash-1017"}
SYSTEM = """You are a helpful assistant working in an isolated Bash terminal.
Repair the repository-discoverable defects specified by the task in /app.
Use the task requirements, the repository's own documentation, public interfaces,
and existing tests to establish expected behavior. Reproduce each relevant failure
before editing, then verify the changed behavior and preserve existing passing tests.
Keep changes within the stated requirements. Leave the existing tests intact.
The terminal is offline. Work with the supplied checkout and dependencies.
Every response must include a Bash tool call. When the work is complete, issue
the standalone command `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`.
"""


def signatures(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"thoughtSignature", "thought_signature", "signature"} and isinstance(item, str):
                yield {"path": [*path, key], "value": item}
            else:
                yield from signatures(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from signatures(item, (*path, index))


def bound_history(wire):
    sizes = [len(json.dumps(message, ensure_ascii=False).encode("utf-8")) for message in wire]
    size = sum(sizes)
    cut = 1
    while size > HISTORY_BYTES:
        start = next((i for i in range(cut + 1, len(wire)) if wire[i]["role"] == "assistant"), None)
        if start is None:
            break
        size -= sum(sizes[cut:start])
        cut = start
    return wire[:1] + wire[cut:], cut - 1


async def receive(client, url, headers, request, on_event=None):
    blocks = []
    active = {}
    usage = {}
    served = stop = None
    finished = False
    async with client.stream("POST", url, headers=headers, json=request) as response:
        if response.status_code != 200:
            raise GatewayHTTPError(response.status_code)
        async for line in response.aiter_lines():
            if not line.startswith("data:") or line.endswith("[DONE]"):
                continue
            try:
                event = json.loads(line[5:])
            except json.JSONDecodeError as error:
                if on_event: on_event({'raw_data': line[5:]})
                raise StreamProtocolError('Invalid JSON in model stream') from error
            if not isinstance(event, dict) or not isinstance(event.get('type'), str):
                raise StreamProtocolError('Model stream event has no type')
            if on_event: on_event(event)
            kind = event["type"]
            index = event.get("index")
            if kind == "message_start":
                served = event["message"]["model"]
                usage.update(event["message"].get("usage", {}))
            elif kind == "content_block_start":
                block = event["content_block"]
                if index in active:
                    raise StreamProtocolError('Repeated model block start')
                active[index] = (block, [])
                blocks.append(block)
            elif kind == "content_block_delta":
                if index not in active:
                    raise StreamProtocolError('Model block delta without active block')
                block, arguments = active[index]
                delta = event["delta"]
                for key, value in delta.items():
                    if key == "partial_json":
                        arguments.append(value)
                    elif key in {"text", "thinking", "signature"}:
                        block[key] = block.get(key, "") + value
                    elif key != "type":
                        block[key] = value
            elif kind == "content_block_stop":
                if index not in active:
                    raise StreamProtocolError('Model block stop without active block')
                block, arguments = active.pop(index)
                if arguments:
                    try:
                        block["input"] = json.loads("".join(arguments))
                    except json.JSONDecodeError as error:
                        raise StreamProtocolError('Incomplete tool JSON in model stream') from error
            elif kind == "message_delta":
                stop = event["delta"].get("stop_reason") or stop
                usage.update(event.get("usage", {}))
            elif kind == "message_stop":
                finished = True
            elif kind == "error":
                raise StreamProtocolError("Model gateway returned a stream error")
    if not finished or not stop or not served or active:
        raise StreamProtocolError("Incomplete model stream")
    return served, blocks, stop, {key: value for key, value in usage.items() if type(value) is int}


class GatewayModel:
    def __init__(self, model, client, bridge, log, signature_log, settings, url, headers, transport_log=None):
        self.model = model
        self.client = client
        self.bridge = bridge
        self.log = log
        self.signature_log = signature_log
        self.settings = settings
        self.url, self.headers = url, headers
        self.transport_log = transport_log or (lambda *args: None)
        self.wire_blocks = []
        self.usage = {"input": 0, "cache": 0, "output": 0}

    def format_message(self, **message):
        return message

    def get_template_vars(self):
        return {"model_name": self.model}

    def serialize(self):
        return {"info": {"config": {"model": {"name": self.model, "max_tokens": MAX_TOKENS,
                                             "sdk_retries": 0, "request_retries": GPT_RETRIES if self.model == 'gpt-6.2-sol' else 0,
                                             "transport": "Messages API"}}}}

    def charge_usage(self, usage):
        cache = usage.get('cache_read_input_tokens', 0)
        self.usage['input'] += usage.get('input_tokens', 0) + cache + usage.get('cache_creation_input_tokens', 0)
        self.usage['cache'] += cache
        self.usage['output'] += usage.get('output_tokens', 0)

    def query(self, messages):
        system = messages[0]["content"]
        wire = []
        for message in messages[1:]:
            role = message["role"]
            if role == "assistant":
                wire.append({"role": role, "content": self.wire_blocks[message["extra"]["index"]]})
            elif role == "tool":
                wire.append({"role": "user", "content": [{
                    "type": "tool_result", "tool_use_id": message["tool_call_id"], "content": message["content"],
                }]})
            else:
                wire.append({"role": role, "content": message["content"]})
        index = len(self.wire_blocks)
        wire, dropped = bound_history(wire)
        self.log("request", request=index + 1, max_tokens=MAX_TOKENS, sdk_retries=0,
                 request_retries=GPT_RETRIES if self.model == 'gpt-6.2-sol' else 0,
                 signature_count=sum(1 for _ in signatures(wire)), history_messages_dropped=dropped,
                 system_sha256=hashlib.sha256(system.encode()).hexdigest(), system_chars=len(system),
                 first_user_sha256=hashlib.sha256(json.dumps(wire[0],ensure_ascii=False).encode()).hexdigest(),
                 history_limit_bytes=HISTORY_BYTES)
        spec = BASH_TOOL["function"]
        request = {"model": self.model, "system": system, "messages": wire, "max_tokens": MAX_TOKENS,
                   "stream": True, "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
                   "tools": [{"name": spec["name"], "description": spec["description"],
                              "input_schema": spec["parameters"]}]}
        if self.model.startswith("deepseek-"):
            request.update(thinking={"type": "adaptive"}, output_config={"effort": "max"})
        served, blocks, stop, usage = self.bridge(receive_with_retries(
            receive, self.client, self.url, self.headers, request,
            lambda event, **data: self.log(event, request=index + 1, **data),
            lambda attempt, event: self.transport_log(index + 1, attempt, event), self.charge_usage))
        if served != EXPECTED[self.model]:
            self.log("model_identity_mismatch",requested=self.model,served=served,usage=usage)
            raise RuntimeError("Unexpected served model ID")
        self.wire_blocks.append(blocks)
        self.charge_usage(usage)
        self.signature_log(index + 1, list(signatures(blocks)))
        public = [{k: v for k, v in block.items() if k not in {"signature", "thoughtSignature", "thought_signature"}}
                  for block in blocks if block["type"] in {"text", "tool_use"}]
        actions = [{"command": block["input"]["command"], "tool_call_id": block["id"]} for block in public
                   if block["type"] == "tool_use" and block["name"] == "bash"
                   and isinstance(block.get("input", {}).get("command"), str)]
        self.log("assistant", turn=index + 1, model=served, content=public, usage=usage, stop=stop)
        message = self.format_message(role="assistant", content=public, extra={"actions": actions, "index": index})
        if not actions:
            # Keep the exact returned assistant blocks for the next turn.
            reason = {'max_tokens': 'length', 'tool_use': 'tool_calls'}.get(stop, stop)
            feedback = Template(self.settings.get('format_error_template', 'Use the bash tool. To finish, issue the submission marker command.'), undefined=StrictUndefined).render(
                error='No valid bash command was returned', finish_reason=reason, has_tool_calls=False)
            raise FormatError(message, self.format_message(
                role="user", content=feedback))
        return message

    def format_observation_messages(self, message, outputs, template_vars=None):
        return format_toolcall_observation_messages(
            actions=message["extra"]["actions"], outputs=outputs,
            observation_template=self.settings["observation_template"], template_vars=template_vars)



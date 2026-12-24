"""Transport regression only. No network access, no task data, no trial."""
import asyncio
import json
import httpx
from harness.messages_agent import completion


def response(request):
    assert json.loads(request.content)["tool_choice"]["disable_parallel_tool_use"]
    blocks = [dict(type="message_start",message={"model":"fixture","usage":{"input_tokens":1}})]
    for i in range(2):
        blocks.extend([
            dict(type="content_block_start", index=1, content_block=dict(
                type="tool_use",name="terminal",id=str(i),input={})),
            dict(type="content_block_delta", index=1, delta=dict(
                type="input_json_delta",partial_json=json.dumps({"command":str(i)}))),
            dict(type="content_block_stop", index=1)])
    blocks.extend([dict(type="message_delta",delta=dict(stop_reason="tool_use"),
                        usage=dict(output_tokens=5)),dict(type="message_stop")])
    return httpx.Response(200, text="".join("data: "+json.dumps(b)+"\n\n" for b in blocks))


async def check():
    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        m,u,c,s = await completion(client,"https://invalid.test/",{}, {},print,1)
        assert m == "fixture" and u["output_tokens"] == 5 and s == "tool_use"
        assert [(x["id"],x["input"]) for x in c] == [("0",{"command":"0"}),("1",{"command":"1"})]
    print("PASS repeated SSE index preserves both tools")


if __name__ == "__main__":
    asyncio.run(check())

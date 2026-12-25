"""Offline transport fault injection: no API calls and no candidate commands."""
import asyncio
import copy
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from harness.gateway_retry import GatewayHTTPError, StreamProtocolError, receive_with_retries
from harness.model_gateway import receive, GatewayModel


def valid_events(model='gpt-6.2-sol'):
    return [
        {'type':'message_start','message':{'model':model,'usage':{'input_tokens':7}}},
        {'type':'content_block_start','index':0,'content_block':{'type':'thinking','thinking':''}},
        {'type':'content_block_delta','index':0,'delta':{'type':'signature_delta','signature':'original-signature'}},
        {'type':'content_block_stop','index':0},
        {'type':'content_block_start','index':1,'content_block':{'type':'tool_use','id':'tool1','name':'bash','input':{}}},
        {'type':'content_block_delta','index':1,'delta':{'type':'input_json_delta','partial_json':'{"command":"echo check"}'}},
        {'type':'content_block_stop','index':1},
        {'type':'message_delta','delta':{'stop_reason':'tool_use'},'usage':{'output_tokens':5}},
        {'type':'message_stop'},
    ]


class Response:
    def __init__(self, events=(), status=200): self.events, self.status_code = events, status
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def aiter_lines(self):
        for event in self.events:
            if isinstance(event, BaseException): raise event
            yield 'data: '+json.dumps(event)


class Client:
    def __init__(self, responses): self.responses, self.requests = iter(responses), []
    def stream(self, method, url, headers, json):
        self.requests.append(copy.deepcopy(json))
        return next(self.responses)


class RetryTests(unittest.IsolatedAsyncioTestCase):
    async def run_request(self, client, model='gpt-6.2-sol'):
        self.logs=[]; self.raw=[]; self.charged=[]
        request={'model':model,'messages':[{'role':'user','content':'unchanged'}], 'max_tokens':128000}
        original=copy.deepcopy(request)
        result=await receive_with_retries(receive, client, 'https://example.test/v1/messages',
            {'Authorization':'unit-only-secret'}, request,
            lambda event,**data:self.logs.append((event,data)),
            lambda attempt,event:self.raw.append((attempt,event)), self.charged.append)
        self.assertEqual(request,original)
        return result

    async def test_duplicate_block_stop_replays_same_request_without_partial_tool(self):
        broken=[{'type':'message_start','message':{'model':'gpt-6.2-sol','usage':{'input_tokens':3}}},
                {'type':'content_block_stop','index':1}]
        client=Client([Response(broken),Response(valid_events())])
        with patch('harness.gateway_retry.asyncio.sleep',new_callable=AsyncMock) as sleep:
            served,blocks,stop,usage=await self.run_request(client)
        self.assertEqual(len(client.requests),2)
        self.assertEqual(client.requests[0],client.requests[1])
        self.assertEqual(blocks[-1]['input'],{'command':'echo check'})
        self.assertEqual(blocks[0]['signature'],'original-signature')
        self.assertEqual(self.charged,[{'input_tokens':3}])
        self.assertEqual((served,stop,usage),('gpt-6.2-sol','tool_use',{'input_tokens':7,'output_tokens':5}))
        sleep.assert_awaited_once_with(2)
        self.assertIn((2,valid_events()[2]),self.raw)
        self.assertNotIn('unit-only-secret',str(self.logs)+str(self.raw))

    async def test_transient_http_503_then_success(self):
        client=Client([Response(status=503),Response(valid_events())])
        with patch('harness.gateway_retry.asyncio.sleep',new_callable=AsyncMock):await self.run_request(client)
        self.assertEqual(len(client.requests),2)

    async def test_authentication_error_is_not_retried(self):
        client=Client([Response(status=401)])
        with self.assertRaises(GatewayHTTPError):await self.run_request(client)
        self.assertEqual(len(client.requests),1)

    async def test_deepseek_has_no_added_retries(self):
        client=Client([Response([{'type':'content_block_stop','index':1}])])
        with self.assertRaises(StreamProtocolError):await self.run_request(client,'deepseek-v4.1-flash')
        self.assertEqual(len(client.requests),1)

    async def test_retry_limit_three_total_attempts(self):
        client=Client([Response(status=429)]*3)
        with patch('harness.gateway_retry.asyncio.sleep',new_callable=AsyncMock) as sleep:
            with self.assertRaises(GatewayHTTPError):await self.run_request(client)
        self.assertEqual(len(client.requests),3)
        self.assertEqual([x.args[0] for x in sleep.await_args_list],[2,8])
        self.assertFalse(self.logs[-1][1]['will_retry'])

    async def test_disconnect_is_retried(self):
        client=Client([Response([httpx.ReadError('unit disconnect')]),Response(valid_events())])
        with patch('harness.gateway_retry.asyncio.sleep',new_callable=AsyncMock):await self.run_request(client)
        self.assertEqual(len(client.requests),2)

    async def test_caller_deadline_includes_backoff(self):
        client=Client([Response(status=503)])
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(.01):await self.run_request(client)
        self.assertEqual(len(client.requests),1)

    async def test_complete_answer_is_not_retried(self):
        client=Client([Response(valid_events())]);await self.run_request(client)
        self.assertEqual(len(client.requests),1)
        self.assertEqual(self.charged,[])


class GatewayAccountingTests(unittest.TestCase):
    def test_failed_attempt_usage_and_final_action_are_recorded_once(self):
        broken=[{'type':'message_start','message':{'model':'gpt-6.2-sol','usage':{'input_tokens':3}}},
                *valid_events()[1:-2], {'type':'content_block_stop','index':1}]
        client=Client([Response(broken),Response(valid_events())]);logs=[];raw=[]
        model=GatewayModel('gpt-6.2-sol',client,asyncio.run,
            lambda event,**data:logs.append((event,data)),lambda *args:None,{},'https://example.test',{},
            transport_log=lambda *args:raw.append(args))
        with patch('harness.gateway_retry.asyncio.sleep',new_callable=AsyncMock):
            answer=model.query([{'role':'system','content':'unit'},{'role':'user','content':'unit'}])
        self.assertEqual(model.usage,{'input':10,'cache':0,'output':5})
        self.assertEqual(answer['extra']['actions'],[{'command':'echo check','tool_call_id':'tool1'}])
        self.assertEqual(len(model.wire_blocks),1)
        self.assertTrue(all(data['request']==1 for event,data in logs if event.startswith('transport_')))
        self.assertTrue(any(attempt==2 and event.get('type')=='message_stop' for _,attempt,event in raw))

    def test_unexpected_model_identity_is_not_retried(self):
        client=Client([Response(valid_events('wrong-model'))])
        model=GatewayModel('gpt-6.2-sol',client,asyncio.run,lambda *a,**k:None,lambda *a:None,{},'https://example.test',{})
        with self.assertRaisesRegex(RuntimeError,'Unexpected served model ID'):
            model.query([{'role':'system','content':'unit'},{'role':'user','content':'unit'}])
        self.assertEqual(len(client.requests),1)


if __name__=='__main__':unittest.main()

"""Bounded request retries; SDK and completed model answers are never retried."""
import asyncio
import httpx


class StreamProtocolError(RuntimeError):
    pass


class GatewayHTTPError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Model gateway returned HTTP {status}")


GPT_RETRIES = 2
BACKOFF_SECONDS = (2, 8)


async def receive_with_retries(receive_once, client, url, headers, request,
                               log, transport_log, failed_usage):
    retries = GPT_RETRIES if request['model'] == 'gpt-6.2-sol' else 0
    for attempt in range(1, retries + 2):
        usage = {}
        log('transport_attempt', attempt=attempt, max_attempts=retries + 1)

        def observe(event):
            transport_log(attempt, event)
            if event.get('type') == 'message_start':
                usage.update(event.get('message', {}).get('usage', {}))
            elif event.get('type') == 'message_delta':
                usage.update(event.get('usage', {}))

        try:
            return await receive_once(client, url, headers, request, on_event=observe)
        except (StreamProtocolError, GatewayHTTPError, httpx.TransportError) as error:
            observed = {k: v for k, v in usage.items() if type(v) is int}
            failed_usage(observed)
            status = getattr(error, 'status', None)
            transient = status is None or status in (408, 429) or 500 <= status < 600
            again = transient and attempt <= retries
            delay = BACKOFF_SECONDS[attempt - 1] if again else 0
            log('transport_attempt_failed', attempt=attempt, max_attempts=retries + 1,
                error_type=type(error).__name__, http_status=status,
                usage=observed, will_retry=again, backoff_seconds=delay)
            if not again:
                raise
            # The caller's original wall-clock deadline covers this await too.
            await asyncio.sleep(delay)

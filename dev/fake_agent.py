"""Minimal scripted ACP peer for exercising the real client over subprocess pipes."""

import asyncio
import json
import sys


def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def update(event, **values):
    send(method="session/update", params={"sessionId": "demo", "update": {"sessionUpdate": event, **values}})


async def prompt(request_id, text):
    try:
        update("agent_thought_chunk", content={"type": "text", "text": "Checking the example workspace."})
        update(
            "tool_call", toolCallId=str(request_id), title="Read example", kind="read", status="in_progress"
        )
        await asyncio.sleep(6 if text == "slow" else 0.15)
        update("tool_call_update", toolCallId=str(request_id), status="completed", rawOutput="Example loaded")
        if text == "error":
            send(id=request_id, error={"code": -32603, "message": "Simulated failure"})
            return
        for chunk in ("**Demo agent**\n\n", "You wrote: ", text):
            update("agent_message_chunk", content={"type": "text", "text": chunk})
            await asyncio.sleep(0.05)
        send(id=request_id, result={"stopReason": "end_turn"})
    except asyncio.CancelledError:
        send(id=request_id, result={"stopReason": "cancelled"})


async def main():
    task = None
    while line := await asyncio.to_thread(sys.stdin.readline):
        message = json.loads(line)
        method = message["method"]
        if method == "initialize":
            send(
                id=message["id"], result={"protocolVersion": 1, "agentInfo": {"name": "Demo", "version": "1"}}
            )
        elif method == "session/new":
            send(id=message["id"], result={"sessionId": "demo"})
        elif method == "session/prompt":
            task = asyncio.create_task(prompt(message["id"], message["params"]["prompt"][0]["text"]))
        elif method == "session/cancel" and task:
            task.cancel()


if __name__ == "__main__":
    asyncio.run(main())

import asyncio
import json
import httpx

async def test_stream():
    url = "http://127.0.0.1:11001/chat/stream"
    payload = {
        "messages": [
            {"role": "user", "content": "Tạo lời chào tới Alice"}
        ],
        "meta": {}
    }

    print(f"Sending request to {url} ...\n")
    async with httpx.AsyncClient(timeout=60.0) as client:
        async with client.stream("POST", url, json=payload) as response:
            print(f"Response status: {response.status_code}")
            print(f"Content-Type: {response.headers.get('content-type')}\n")

            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    data_str = line[6:]
                    if data_str == "[DONE]":
                        print("\nReceived [DONE] signal.")
                        break
                    try:
                        event = json.loads(data_str)
                        evt_type = event.get("type")
                        if evt_type == "token":
                            print(event.get("content", ""), end="", flush=True)
                        elif evt_type == "reasoning":
                            print(f"[REASONING]: {event.get('content', '')}", end="", flush=True)
                        elif evt_type == "tool_start":
                            print(f"\n[TOOL START]: {event.get('tools')}")
                        elif evt_type == "tool_result":
                            print(f"\n[TOOL RESULT]: {event.get('name')} -> {event.get('result')[:100]}...")
                        elif evt_type == "done":
                            print(f"\n[DONE EVENT]: {len(event.get('new_messages', []))} messages generated.")
                        elif evt_type == "error":
                            print(f"\n[ERROR]: {event.get('detail')}")
                    except json.JSONDecodeError:
                        print(f"\nRaw data: {data_str}")

if __name__ == "__main__":
    asyncio.run(test_stream())

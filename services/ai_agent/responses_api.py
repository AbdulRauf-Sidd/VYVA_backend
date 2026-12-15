"""
Converts between how the agent keeps a conversation (role/content messages, as saved in ai_agent_messages) and
what OpenAI's Responses API expects.
"""


def to_input_items(messages: list[dict]) -> list[dict]:
    """Messages as Responses API input: tool calls and their results become separate items."""
    items = []
    for message in messages:
        if message["role"] == "tool":
            items.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                          "output": message["content"]})
            continue
        if message.get("content"):
            items.append({"role": message["role"], "content": message["content"]})
        for call in message.get("tool_calls") or []:
            items.append({"type": "function_call", "call_id": call["id"],
                          "name": call["function"]["name"], "arguments": call["function"]["arguments"]})
    return items


def to_tools(tool_definitions: list[dict]) -> list[dict]:
    """The Responses API puts name and parameters directly on the tool. strict is off: our tools have optional fields."""
    return [{"type": "function", "strict": False, **definition["function"]} for definition in tool_definitions]

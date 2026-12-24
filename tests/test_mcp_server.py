"""Exercises the server through the MCP protocol, not by calling Python functions."""

import asyncio

from mcp import Client

from mcp_server.server import build_server
from mcp_server.tools import TOOLS

REFUND = {
    "customer_id": "CUS-1001",
    "invoice_id": "INV-2001",
    "amount_cents": 4_000,
    "reason": "Duplicate charge",
    "idempotency_key": "refund-key-1",
}


def test_tools_are_listed_with_annotations(engine, settings):
    async def scenario():
        async with Client(build_server(engine, settings)) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(scenario())}
    assert set(tools) == set(TOOLS)
    assert tools["search_tickets"].annotations.read_only_hint is True
    assert tools["issue_refund"].annotations.destructive_hint is True
    for name, tool in tools.items():
        declared = set(tool.input_schema["properties"]) - {"approval_token"}
        assert declared == set(TOOLS[name].args_model.model_fields)


def test_refund_needs_a_human_and_then_runs(env, engine, settings):
    async def call(arguments):
        async with Client(build_server(engine, settings)) as client:
            return (await client.call_tool("issue_refund", arguments)).structured_content

    pending = asyncio.run(call(REFUND))
    assert pending["status"] == "pending_approval"

    from guardrails.gateway import GatewayResult

    token = env.approve(GatewayResult(**pending))
    done = asyncio.run(call(REFUND | {"approval_token": token}))
    assert done["status"] == "executed"
    assert env.refunded() == 4_000

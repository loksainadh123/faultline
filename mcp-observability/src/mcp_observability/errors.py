"""The one error type tools raise on purpose. Kept apart from toolkit.py, which loads
the MCP SDK, so the runbook indexer (no MCP) can share the modules that raise it."""


class ToolCallError(Exception):
    """The call can't be answered (backend down, request out of scope); the message is
    written for the model and safe to show it. Any other exception is hidden by the SDK."""

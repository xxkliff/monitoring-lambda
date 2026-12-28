"""Hermes 0.19 ACP enables coding tools by default, independently of profile YAML."""
import json
import os
import sys


def permitted_tools():
    names = {"read_admissions"}
    if os.environ.get("MAI_SYNTHETIC_DEMO") == "1":
        names.update({"search_synthetic_ege_results", "get_synthetic_ege_results",
                      "list_synthetic_ege_candidates"})
    return {"mcp__mai_agent__" + name for name in names}


def restrict():
    # Set policy before run_agent or the ACP adapter import references by value.
    import toolsets
    toolsets.TOOLSETS["hermes-acp"] = {"description": "Local admissions MCP only", "tools": []}
    import model_tools
    from tools.registry import registry
    allowed = permitted_tools()
    original = model_tools.get_tool_definitions
    execute = model_tools.handle_function_call
    dispatch = registry.dispatch

    def definitions(*args, **kwargs):
        return [t for t in original(*args, **kwargs) if t["function"]["name"] in allowed]

    def call(function_name, *args, **kwargs):
        if function_name not in allowed:
            return json.dumps({"error": "Tool not permitted"})
        return execute(function_name, *args, **kwargs)

    def guarded_dispatch(name, *args, **kwargs):
        if name not in allowed:
            return json.dumps({"error": "Tool not permitted"})
        return dispatch(name, *args, **kwargs)

    model_tools.get_tool_definitions = definitions
    model_tools.handle_function_call = call
    registry.dispatch = guarded_dispatch


if __name__ == "__main__":
    restrict()
    from acp_adapter.entry import main
    sys.exit(main())

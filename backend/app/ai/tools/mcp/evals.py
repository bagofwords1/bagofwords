"""MCP adapters for the existing, agent-authorized eval lifecycle.

Keep validation, case/run visibility, and side effects in the internal tools.
MCP has no training report or wake consumer: callers select agent scopes
explicitly and retrieve background results with get_eval_run.
"""
from app.ai.tools.mcp.base import MCPTool
from app.ai.tools.implementations.search_evals import SearchEvalsTool
from app.ai.tools.implementations.list_eval_suites import ListEvalSuitesTool
from app.ai.tools.implementations.create_eval import CreateEvalTool
from app.ai.tools.implementations.edit_eval import EditEvalTool
from app.ai.tools.implementations.run_eval import RunEvalTool
from app.ai.tools.implementations.stop_eval_run import StopEvalRunTool
from app.ai.tools.implementations.get_eval_runs import GetEvalRunsTool
from app.ai.tools.implementations.get_eval_run import GetEvalRunTool


# The authoring schemas a client sees. The in-app tools' own ones carry every
# legacy rule shape and the training agent's writing guide, which cost each MCP
# client thousands of tokens up front. Input is still validated by the in-app
# models, so a shape left out here (`field` rules on an old case) stays valid.
_STRINGS = {"type": "array", "items": {"type": "string"}}
_PROMPT = {
    "type": "object",
    "description": "The user question to replay, verbatim: not 'create an eval that...', and not the expected answer.",
    "properties": {
        "content": {"type": "string", "minLength": 1},
        "mode": {"type": "string", "description": "chat (default), deep or training."},
        "model_id": {"type": "string", "description": "Pin a model. Omit for the organization's default."},
    },
    "required": ["content"],
}
_EXPECTATIONS = {
    "type": "object",
    "description": "What a correct run looks like: usually one tool.calls rule and one judge rule.",
    "properties": {
        "rules": {"type": "array", "items": {"anyOf": [
            {
                "type": "object",
                "description": "A tool the run must call (min_calls) or must not call (max_calls: 0).",
                "properties": {
                    "type": {"const": "tool.calls"},
                    "tool": {"type": "string", "description": "e.g. create_data"},
                    "min_calls": {"type": "integer"},
                    "max_calls": {"type": "integer"},
                },
                "required": ["type", "tool"],
            },
            {
                "type": "object",
                "description": "A rubric another model grades the run against.",
                "properties": {
                    "type": {"const": "judge"},
                    "prompt": {"type": "string", "description": (
                        "State the output shape (a list or one number), the filters and definitions that make "
                        "it correct, and 1-2 plausible wrong answers to reject. Do not restate the question."
                    )},
                },
                "required": ["type", "prompt"],
            },
            {
                "type": "object",
                "description": "Tools in the order they must be called.",
                "properties": {
                    "type": {"const": "ordering"},
                    "sequence": {"type": "array", "items": {
                        "type": "object", "properties": {"tool_or_bind": {"type": "string"}},
                        "required": ["tool_or_bind"],
                    }},
                },
                "required": ["type", "sequence"],
            },
        ]}},
    },
    "required": ["rules"],
}


class EvalMCPTool(MCPTool):
    tool_class = None

    @property
    def name(self):
        return self.tool_class().name

    @property
    def description(self):
        return self.tool_class().description + (
            " MCP uses the same agent eval-management permissions as the web app. "
            "Supply agent data_source_ids explicitly when creating scoped cases; "
            "unscoped cases require org-level manage_evals. "
            "Background results are available through get_eval_run."
        )

    @property
    def required_ds_permission(self):
        return "manage_evals"

    @property
    def input_schema(self):
        return self.tool_class().input_model.model_json_schema()

    async def execute(self, args, db, user, organization):
        runtime = {"db": db, "user": user, "organization": organization, "mode": "training"}
        result = None
        async for event in self.tool_class().run_stream(args, runtime):
            if event.type == "tool.error":
                return {"success": False, "error_message": event.payload.get("error"),
                        "code": event.payload.get("code")}
            if event.type == "tool.end":
                result = event.payload.get("output")
        if result is None:
            raise RuntimeError(f"{self.name} completed without an output")
        return result


class SearchEvalsMCPTool(EvalMCPTool):
    tool_class = SearchEvalsTool
    read_only_hint = True


class ListEvalSuitesMCPTool(EvalMCPTool):
    tool_class = ListEvalSuitesTool
    read_only_hint = True

    @property
    def description(self):
        return (
            "List the eval suites (groups of eval cases) with their id, home agent and number of cases, "
            "empty ones included. Use it to pick the suite_id for create_eval, edit_eval or run_eval."
        )


class CreateEvalMCPTool(EvalMCPTool):
    tool_class = CreateEvalTool
    read_only_hint = False
    destructive_hint = False

    @property
    def description(self):
        return (
            "Create an eval case: a user question and what a correct answer to it looks like. Check "
            "search_evals for a near-duplicate first. Needs eval-management rights on every agent in "
            "data_source_ids; a case without agents needs them for the whole organization."
        )

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "prompt": _PROMPT,
                "expectations": _EXPECTATIONS,
                "data_source_ids": {**_STRINGS, "description": "Agents the case runs on (ids from browse_agents)."},
                "suite_id": {"type": "string", "description": "From list_eval_suites. Omit for the drafts suite."},
                "tags": _STRINGS,
                "status": {"enum": ["active", "draft"], "description": "Default active. Suite runs skip drafts."},
                "destination": {"enum": ["folder", "agents", "global"],
                                "description": "Who the case is for. Ask the user if unclear."},
                "folder_id": {"type": "string", "description": "The folder, with destination 'folder'."},
            },
            "required": ["name", "prompt", "expectations"],
        }


class EditEvalMCPTool(EvalMCPTool):
    tool_class = EditEvalTool
    read_only_hint = False
    # Replaces the case in place: no earlier version is kept.
    destructive_hint = True

    @property
    def description(self):
        return (
            "Change an eval case (find it with search_evals): activate a draft, archive, rename, re-tag, "
            "move it to another suite, or replace its question or expectations. Only the fields passed "
            "change. For a different question use create_eval: past results would no longer compare."
        )

    @property
    def input_schema(self):
        return {
            "type": "object",
            "properties": {
                "case_id": {"type": "string"},
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "status": {"enum": ["active", "draft", "archived"], "description": "'archived' keeps the results."},
                "prompt": _PROMPT,
                "expectations": {**_EXPECTATIONS,
                                 "description": "Replaces every rule of the case (shapes as in create_eval)."},
                "tags": {**_STRINGS, "description": "Replaces the tags."},
                "suite_id": {"type": "string", "description": "Move it to this suite (list_eval_suites)."},
            },
            "required": ["case_id"],
        }


class RunEvalMCPTool(EvalMCPTool):
    tool_class = RunEvalTool
    read_only_hint = False
    destructive_hint = False

    @property
    def description(self):
        return (
            "Run selected eval cases or the active cases in a suite. Requires eval-management "
            "authority over every agent each case targets; global cases require org-level "
            "manage_evals. Returns a background run_id by default. Poll get_eval_run for "
            "status and results, or stop_eval_run to cancel. No chat wake-up is sent."
        )

    @property
    def input_schema(self):
        schema = super().input_schema
        schema["properties"]["wait_s"]["description"] = (
            "Seconds to wait for results (0-600). Default 0 returns a background run_id "
            "immediately. Retrieve results with get_eval_run when detached."
        )
        return schema


class StopEvalRunMCPTool(EvalMCPTool):
    tool_class = StopEvalRunTool
    read_only_hint = False
    destructive_hint = True


class GetEvalRunsMCPTool(EvalMCPTool):
    tool_class = GetEvalRunsTool
    read_only_hint = True


class GetEvalRunMCPTool(EvalMCPTool):
    tool_class = GetEvalRunTool
    read_only_hint = True

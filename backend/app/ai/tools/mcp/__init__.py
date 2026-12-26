"""MCP Tools - External API for LLM integrations (Claude, Cursor, etc.)

MCP tools are fully separate from internal planner tools.
They can wrap internal services/tools as needed.
"""

from .create_report import CreateReportTool
from .get_context import GetContextTool
from .folders import BrowseAgentsTool
from .inspect_data import InspectDataMCPTool
from .create_data import CreateDataMCPTool
from .create_artifact import CreateArtifactMCPTool
from .edit_artifact import EditArtifactMCPTool
from .artifact_resources import ManageArtifactResourcesMCPTool
from .send_email import SendEmailMCPTool
from .list_agent_tools import ListAgentToolsMCPTool
from .server_info import GetServerInfoMCPTool
from .execute_mcp import ExecuteMCPMCPTool
from .instructions import (
    ListInstructionsMCPTool,
    ReadInstructionMCPTool,
    CreateInstructionMCPTool,
    EditInstructionMCPTool,
    DeleteInstructionMCPTool,
)
from .entities import DescribeEntityMCPTool, ListEntitiesMCPTool
from .schema_tools import DescribeTablesMCPTool, EditSchemaMCPTool
from .app_tools import GetVisualizationMCPTool, GetArtifactDataMCPTool
from .get_artifact import GetArtifactMCPTool
from .artifact_sharing import ArtifactSettingsMCPTool, ListArtifactsMCPTool
from .read_query import ReadQueryMCPTool
from .file_upload import CreateFileUploadMCPTool
from .run_completion import RunCompletionTool, GetCompletionTool, StopCompletionTool
from .discovery import ListModelsTool, ListReportsTool, GetReportTool

from .evals import (
    SearchEvalsMCPTool, CreateEvalMCPTool, EditEvalMCPTool, RunEvalMCPTool,
    StopEvalRunMCPTool, GetEvalRunsMCPTool, GetEvalRunMCPTool, ListEvalSuitesMCPTool,
)

MCP_TOOLS = {
    "search_evals": SearchEvalsMCPTool,
    "list_eval_suites": ListEvalSuitesMCPTool,
    "create_eval": CreateEvalMCPTool,
    "edit_eval": EditEvalMCPTool,
    "run_eval": RunEvalMCPTool,
    "stop_eval_run": StopEvalRunMCPTool,
    "get_eval_runs": GetEvalRunsMCPTool,
    "get_eval_run": GetEvalRunMCPTool,
    "browse_agents": BrowseAgentsTool,
    # Full agent runs (progress / MCP tasks) and the lookups their parameters need
    "run_completion": RunCompletionTool,
    "get_completion": GetCompletionTool,
    "stop_completion": StopCompletionTool,
    "list_models": ListModelsTool,
    "list_reports": ListReportsTool,
    "get_report": GetReportTool,
    "create_report": CreateReportTool,
    "create_file_upload": CreateFileUploadMCPTool,
    "get_context": GetContextTool,
    "inspect_data": InspectDataMCPTool,
    "create_data": CreateDataMCPTool,
    "read_query": ReadQueryMCPTool,
    "create_artifact": CreateArtifactMCPTool,
    "edit_artifact": EditArtifactMCPTool,
    "get_artifact": GetArtifactMCPTool,
    "list_artifacts": ListArtifactsMCPTool,
    "artifact_settings": ArtifactSettingsMCPTool,
    "manage_artifact_resources": ManageArtifactResourcesMCPTool,
    "send_email": SendEmailMCPTool,
    # Which BOW release this server runs
    "get_server_info": GetServerInfoMCPTool,
    # Agent tool gateway (MCP servers + custom APIs attached to an agent)
    "list_agent_tools": ListAgentToolsMCPTool,
    "execute_mcp": ExecuteMCPMCPTool,
    # Instruction management tools
    "list_instructions": ListInstructionsMCPTool,
    "read_instruction": ReadInstructionMCPTool,
    "create_instruction": CreateInstructionMCPTool,
    "edit_instruction": EditInstructionMCPTool,
    "delete_instruction": DeleteInstructionMCPTool,
    # Saved queries (catalog entities)
    "list_entities": ListEntitiesMCPTool,
    "describe_entity": DescribeEntityMCPTool,
    # Agent schema tools (read: anyone who can see the agent; write: agent managers)
    "describe_tables": DescribeTablesMCPTool,
    "edit_schema": EditSchemaMCPTool,
    # App-only tools (hidden from LLM, used by MCP App UIs)
    "get_visualization": GetVisualizationMCPTool,
    "get_artifact_data": GetArtifactDataMCPTool,
}


def get_mcp_tool(name: str):
    """Get an MCP tool class by name."""
    return MCP_TOOLS.get(name)


def list_mcp_tools(include_app_only: bool = True):
    """List available MCP tools with their schemas.

    Args:
        include_app_only: If True, includes all tools. If False, excludes
            tools with visibility=["app"] (for tools/list sent to the LLM).
    """
    tools = []
    for tool_cls in MCP_TOOLS.values():
        tool = tool_cls()
        if not tool.is_available:
            continue
        if not include_app_only and "model" not in tool.visibility:
            continue
        tools.append(tool.to_schema())
    return tools

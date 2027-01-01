// Tool-call card registry: which component renders a tool execution.
// Shared by the report chat (pages/reports/[id]/index.vue) and the
// sub-agent run panel, so a sub-agent's tool calls render exactly as the
// chat renders them.
import AddParameterTool from '~/components/tools/AddParameterTool.vue'
import ArtifactSettingsTool from '~/components/tools/ArtifactSettingsTool.vue'
import AttachFileTool from '~/components/tools/AttachFileTool.vue'
import BowHelpTool from '~/components/tools/BowHelpTool.vue'
import BrowserTool from '~/components/tools/BrowserTool.vue'
import BrowserVisionTool from '~/components/tools/BrowserVisionTool.vue'
import CancelScheduledTaskTool from '~/components/tools/CancelScheduledTaskTool.vue'
import CancelWaitTool from '~/components/tools/CancelWaitTool.vue'
import ClarifyTool from '~/components/tools/ClarifyTool.vue'
import CreateAgentTool from '~/components/tools/CreateAgentTool.vue'
import CreateArtifactTool from '~/components/tools/CreateArtifactTool.vue'
import CreateBroadcastTool from '~/components/tools/CreateBroadcastTool.vue'
import CreateDashboardTool from '~/components/tools/CreateDashboardTool.vue'
import CreateDataTool from '~/components/tools/CreateDataTool.vue'
import CreateDemoDatasetTool from '~/components/tools/CreateDemoDatasetTool.vue'
import CreateDocTool from '~/components/tools/CreateDocTool.vue'
import CreateEvalTool from '~/components/tools/CreateEvalTool.vue'
import CreateInstructionTool from '~/components/tools/CreateInstructionTool.vue'
import CreateNoteTool from '~/components/tools/CreateNoteTool.vue'
import CreatePromptTool from '~/components/tools/CreatePromptTool.vue'
import CreateScheduledTaskTool from '~/components/tools/CreateScheduledTaskTool.vue'
import CreateWatchTool from '~/components/tools/CreateWatchTool.vue'
import EditWatchTool from '~/components/tools/EditWatchTool.vue'
import CreateWidgetTool from '~/components/tools/CreateWidgetTool.vue'
import DecisionTool from '~/components/tools/DecisionTool.vue'
import DelegateTool from '~/components/tools/DelegateTool.vue'
import DeleteListRowsTool from '~/components/tools/DeleteListRowsTool.vue'
import UpdateBrandingTool from '~/components/tools/UpdateBrandingTool.vue'
import DescribeEntityTool from '~/components/tools/DescribeEntityTool.vue'
import DescribeTablesTool from '~/components/tools/DescribeTablesTool.vue'
import EditArtifactTool from '~/components/tools/EditArtifactTool.vue'
import EditDocTool from '~/components/tools/EditDocTool.vue'
import EditEvalTool from '~/components/tools/EditEvalTool.vue'
import MoveEvalsTool from '~/components/tools/MoveEvalsTool.vue'
import EditInstructionTool from '~/components/tools/EditInstructionTool.vue'
import EditNoteTool from '~/components/tools/EditNoteTool.vue'
import EditPromptTool from '~/components/tools/EditPromptTool.vue'
import EditScheduledTaskTool from '~/components/tools/EditScheduledTaskTool.vue'
import ExecuteCodeTool from '~/components/tools/ExecuteCodeTool.vue'
import GenerateImageTool from '~/components/tools/GenerateImageTool.vue'
import GenericTool from '~/components/tools/GenericTool.vue'
import GetConnectionTool from '~/components/tools/GetConnectionTool.vue'
import GetEvalRunTool from '~/components/tools/GetEvalRunTool.vue'
import GetEvalRunsTool from '~/components/tools/GetEvalRunsTool.vue'
import GrepFilesTool from '~/components/tools/GrepFilesTool.vue'
import InspectDataTool from '~/components/tools/InspectDataTool.vue'
import InstructionSuggestions from '@/components/InstructionSuggestions.vue'
import ListConnectionsTool from '~/components/tools/ListConnectionsTool.vue'
import ListFilesTool from '~/components/tools/ListFilesTool.vue'
import ListSchemaTool from '~/components/tools/ListSchemaTool.vue'
import MCPTool from '~/components/tools/MCPTool.vue'
import ManageArtifactResourcesTool from '~/components/tools/ManageArtifactResourcesTool.vue'
import MemoryTool from '~/components/tools/MemoryTool.vue'
import MessageSubAgentTool from '~/components/tools/MessageSubAgentTool.vue'
import NotifyTool from '~/components/tools/NotifyTool.vue'
import ReactToMessageTool from '~/components/tools/ReactToMessageTool.vue'
import ReadArtifactActivityTool from '~/components/tools/ReadArtifactActivityTool.vue'
import ReadArtifactTool from '~/components/tools/ReadArtifactTool.vue'
import ReadExcelAsCsvTool from '~/components/tools/ReadExcelAsCsvTool.vue'
import ReadExcelRangeTool from '~/components/tools/ReadExcelRangeTool.vue'
import ReadFileTool from '~/components/tools/ReadFileTool.vue'
import ReadInstructionTool from '~/components/tools/ReadInstructionTool.vue'
import ReadQueryTool from '~/components/tools/ReadQueryTool.vue'
import ReadReportTool from '~/components/tools/ReadReportTool.vue'
import ReadResourcesTool from '~/components/tools/ReadResourcesTool.vue'
import ReadSubAgentTool from '~/components/tools/ReadSubAgentTool.vue'
import RequestAgentSigninTool from '~/components/tools/RequestAgentSigninTool.vue'
import RequestSecretTool from '~/components/tools/RequestSecretTool.vue'
import RouteModelTool from '~/components/tools/RouteModelTool.vue'
import RunBroadcastTool from '~/components/tools/RunBroadcastTool.vue'
import RunEvalTool from '~/components/tools/RunEvalTool.vue'
import RunInSandboxTool from '~/components/tools/RunInSandboxTool.vue'
import RunQueryTool from '~/components/tools/RunQueryTool.vue'
import SandboxTool from '~/components/tools/SandboxTool.vue'
import SearchAgentsTool from '~/components/tools/SearchAgentsTool.vue'
import SearchEvalsTool from '~/components/tools/SearchEvalsTool.vue'
import SearchFilesTool from '~/components/tools/SearchFilesTool.vue'
import SearchInstructionsTool from '~/components/tools/SearchInstructionsTool.vue'
import SearchPromptsTool from '~/components/tools/SearchPromptsTool.vue'
import SearchSavedQueriesTool from '~/components/tools/SearchSavedQueriesTool.vue'
import SearchReportsTool from '~/components/tools/SearchReportsTool.vue'
import SendEmailTool from '~/components/tools/SendEmailTool.vue'
import SetReportAgentsTool from '~/components/tools/SetReportAgentsTool.vue'
import StopEvalRunTool from '~/components/tools/StopEvalRunTool.vue'
import StopSubAgentTool from '~/components/tools/StopSubAgentTool.vue'
import SubmitListTool from '~/components/tools/SubmitListTool.vue'
import WaitTool from '~/components/tools/WaitTool.vue'
import WebFetchTool from '~/components/tools/WebFetchTool.vue'
import WebSearchTool from '~/components/tools/WebSearchTool.vue'
import WriteCsvTool from '~/components/tools/WriteCsvTool.vue'
import WriteOfficeJsCodeTool from '~/components/tools/WriteOfficeJsCodeTool.vue'
import WriteToExcelTool from '~/components/tools/WriteToExcelTool.vue'

import ModelTrainingCard from '~/components/training/ModelTrainingCard.vue'

export function getToolComponent(toolName: string): any {
	// Native per-list tools (submit_<list>) stream under their own name
	// before the gateway rewrite to submit_list.
	if (toolName?.startsWith('submit_')) return SubmitListTool
	// Native MCP tools (mcp__<connection>__<tool>) and call_tool stream under
	// their own name before the rewrite to execute_mcp.
	if (toolName?.startsWith('mcp__')) return MCPTool
	switch (toolName) {
        case 'train_model':
        case 'prepare_training':
        case 'prepare_training_dataset':
        case 'model_training_run':
            return ModelTrainingCard
    // 'create_data_model' removed
		case 'create_widget':
			return CreateWidgetTool
    case 'create_data':
      return CreateDataTool
			case 'describe_tables':
				return DescribeTablesTool
		case 'bow_help':
			return BowHelpTool
		case 'describe_entity':
			return DescribeEntityTool
		case 'create_and_execute_code':
			return ExecuteCodeTool
		case 'create_dashboard':
			return CreateDashboardTool
		case 'manage_artifact_resources':
            return ManageArtifactResourcesTool
        case 'create_artifact':
			return CreateArtifactTool
		case 'read_artifact':
			return ReadArtifactTool
		case 'read_artifact_activity':
			return ReadArtifactActivityTool
		case 'read_query':
			return ReadQueryTool
		case 'run_query':
			return RunQueryTool
		case 'add_parameter':
			return AddParameterTool
		case 'search_reports':
			return SearchReportsTool
		case 'read_report':
			return ReadReportTool
		case 'edit_artifact':
			return EditArtifactTool
		case 'create_doc':
			return CreateDocTool
		case 'edit_doc':
			return EditDocTool
		case 'create_note':
			return CreateNoteTool
		case 'submit_list':
			return SubmitListTool
		case 'edit_note':
			return EditNoteTool
		case 'create_memory':
		case 'edit_memory':
		case 'search_memory':
			return MemoryTool
		case 'route_model':
			return RouteModelTool
		case 'decision':
			return DecisionTool
		case 'read_resources':
			return ReadResourcesTool
		case 'inspect_data':
			return InspectDataTool
		case 'search_mcps':
		case 'search_tools':
		case 'call_tool':
		case 'execute_mcp':
			return MCPTool
		case 'write_csv':
			return WriteCsvTool
		case 'write_to_excel':
			return WriteToExcelTool
		case 'write_officejs_code':
			return WriteOfficeJsCodeTool
		case 'read_excel_range':
			return ReadExcelRangeTool
		case 'read_excel_as_csv':
			return ReadExcelAsCsvTool
		case 'search_files':
		case 'search_email':
		case 'search_chat_messages':
		case 'search_notes':
			return SearchFilesTool
		case 'grep_files':
		case 'grep_notes':
			return GrepFilesTool
		case 'list_files':
		case 'list_emails':
		case 'list_chat_messages':
		case 'list_notes':
			return ListFilesTool
		case 'read_file':
		case 'read_email':
		case 'read_chat_thread':
		case 'read_note':
			return ReadFileTool
		case 'generate_image':
			return GenerateImageTool
		case 'attach_file':
			return AttachFileTool
		case 'run_in_sandbox':
			return RunInSandboxTool
		case 'create_sandbox':
		case 'sandbox_status':
		case 'delete_sandbox':
			return SandboxTool
		case 'suggest_instructions':
			return InstructionSuggestions
		case 'create_instruction':
			return CreateInstructionTool
		case 'edit_instruction':
			return EditInstructionTool
		case 'send_email':
			return SendEmailTool
		case 'react_to_message':
			return ReactToMessageTool
		case 'notify':
			return NotifyTool
		case 'create_scheduled_task':
			return CreateScheduledTaskTool
		case 'create_watch':
			return CreateWatchTool
		case 'edit_watch':
			return EditWatchTool
		case 'wait':
			return WaitTool
		case 'delegate':
			return DelegateTool
		case 'message_sub_agent':
			return MessageSubAgentTool
		case 'read_sub_agent':
			return ReadSubAgentTool
		case 'stop_sub_agent':
			return StopSubAgentTool
		case 'cancel_scheduled_task':
			return CancelScheduledTaskTool
		case 'edit_scheduled_task':
			return EditScheduledTaskTool
		case 'artifact_settings':
			return ArtifactSettingsTool
		case 'search_instructions':
			return SearchInstructionsTool
		case 'read_instruction':
			return ReadInstructionTool
		case 'create_prompt':
			return CreatePromptTool
		case 'edit_prompt':
			return EditPromptTool
		case 'search_prompts':
			return SearchPromptsTool
		case 'search_saved_queries':
			return SearchSavedQueriesTool
		case 'list_connections':
			return ListConnectionsTool
		case 'get_connection':
			return GetConnectionTool
		case 'create_agent':
			return CreateAgentTool
		case 'create_demo_dataset':
			return CreateDemoDatasetTool
		case 'create_broadcast':
			return CreateBroadcastTool
		case 'run_broadcast':
			return RunBroadcastTool
		case 'create_list':
		case 'edit_list':
			return ListSchemaTool
		case 'delete_list_rows':
			return DeleteListRowsTool
		case 'update_branding':
			return UpdateBrandingTool
		case 'search_agents':
			return SearchAgentsTool
		case 'request_agent_signin':
			return RequestAgentSigninTool
		case 'request_secret':
			return RequestSecretTool
		case 'set_report_agents':
			return SetReportAgentsTool
		case 'search_evals':
			return SearchEvalsTool
		case 'create_eval':
			return CreateEvalTool
		case 'run_eval':
			return RunEvalTool
		case 'edit_eval':
			return EditEvalTool
		case 'move_evals':
			return MoveEvalsTool
		case 'get_eval_run':
			return GetEvalRunTool
		case 'get_eval_runs':
			return GetEvalRunsTool
		case 'stop_eval_run':
			return StopEvalRunTool
		case 'cancel_wait':
			return CancelWaitTool
		case 'execute_code':
		case 'execute_sql':
			return ExecuteCodeTool
		case 'web_fetch':
			return WebFetchTool
		case 'web_search':
			return WebSearchTool
		case 'browser_navigate':
		case 'browser_snapshot':
		case 'browser_extract':
		case 'browser_act':
			return BrowserTool
		case 'browser_vision':
			return BrowserVisionTool
		case 'clarify':
			return ClarifyTool
		default:
			return GenericTool
	}
}

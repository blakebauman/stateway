"""Span attribute names.

The ``gen_ai.*`` names follow the OpenTelemetry GenAI semantic conventions. They are defined
here rather than imported from the incubating conventions module, whose import path is not
stable; a test checks them against the published package. The ``doris.*`` names are this
project's extensions.
"""

GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_PROVIDER_NAME = "gen_ai.provider.name"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
GEN_AI_TOOL_CALL_ID = "gen_ai.tool.call.id"
GEN_AI_AGENT_ID = "gen_ai.agent.id"
GEN_AI_CONVERSATION_ID = "gen_ai.conversation.id"

DORIS_SKILL_NAME = "doris.skill.name"
DORIS_SKILL_VERSION = "doris.skill.version"
DORIS_SKILL_BUNDLE = "doris.skill.bundle_digest"
DORIS_INTENT = "doris.intent"
DORIS_DECISION_ID = "doris.decision.id"
DORIS_DECISION_OUTCOME = "doris.decision.outcome"
DORIS_DECISION_REASON = "doris.decision.reason_code"
DORIS_POLICY_IDS = "doris.policy.ids"
DORIS_POLICY_BUNDLE = "doris.policy.bundle_digest"

OPERATION_CHAT = "chat"
OPERATION_EXECUTE_TOOL = "execute_tool"
OPERATION_INVOKE_AGENT = "invoke_agent"

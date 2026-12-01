"""Span attribute names.

The ``gen_ai.*`` names follow the OpenTelemetry GenAI semantic conventions. They are defined
here rather than imported from the incubating conventions module, whose import path is not
stable; a test checks them against the published package. The ``stateway.*`` names are this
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

STATEWAY_SKILL_NAME = "stateway.skill.name"
STATEWAY_SKILL_VERSION = "stateway.skill.version"
STATEWAY_SKILL_BUNDLE = "stateway.skill.bundle_digest"
STATEWAY_INTENT = "stateway.intent"
STATEWAY_DECISION_ID = "stateway.decision.id"
STATEWAY_DECISION_OUTCOME = "stateway.decision.outcome"
STATEWAY_DECISION_REASON = "stateway.decision.reason_code"
STATEWAY_POLICY_IDS = "stateway.policy.ids"
STATEWAY_POLICY_BUNDLE = "stateway.policy.bundle_digest"

OPERATION_CHAT = "chat"
OPERATION_EXECUTE_TOOL = "execute_tool"
OPERATION_INVOKE_AGENT = "invoke_agent"

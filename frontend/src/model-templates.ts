/* Owner, 2026-11-12: Add model starts from a provider and a popular model.
 *
 * Sources, all from pinned Hermes 0.21.5:
 *  - API addresses: hermes_cli/auth.py (provider table) and hermes_cli/doctor_connectivity.py (Kimi).
 *  - Model IDs: hermes_cli/models_catalog_static.py (curated lists) and this platform's
 *    workspaces/model_family.py for the Claude 5.5 and GPT-6 families it knows.
 *  - Context windows: agent/model_metadata.py DEFAULT_CONTEXT_LENGTHS.
 *  - Maximum responses: agent/anthropic_adapter.py _ANTHROPIC_OUTPUT_LIMITS (the same table as
 *    workspaces/model_endpoint.py KNOWN_OUTPUT_LIMITS); where Hermes has none, `output` is
 *    undefined and the form keeps the platform's maximum as a value to check.
 * A model whose context window Hermes does not list is left out, except GPT-6.1 (owner, 2026-11-12), marked below. Each value is capped at the
 * platform's bounds when the form uses it. A template only fills the form; the server checks
 * every value again, and Test connection proves the model answers. */
export type ModelTemplate = {id: string; label: string; context: number; output?: number};
export type ModelProvider = {id: string; label: string; kind: string; url: string; help: string;
  models: ModelTemplate[]; servers?: {kind: string; label: string; url: string; model: string}[]};

export const MODEL_PROVIDERS: ModelProvider[] = [
  {id: 'anthropic', label: 'Anthropic (Claude)', kind: 'anthropic', url: 'https://api.anthropic.com',
    help: 'Uses your company’s Anthropic key.',
    models: [
      // Hermes: claude-fable 1,000,000 context (model_metadata.py) and 128,000 output (anthropic_adapter.py).
      {id: 'claude-fable-5-2', label: 'Claude Fable 5.2', context: 1_000_000, output: 128_000},
      {id: 'claude-fable-5-1', label: 'Claude Fable 5.1', context: 1_000_000, output: 128_000},
      // Opus 5.6, Opus 5.5, and Haiku 5.5 from Anthropic's model overview (1M context, 128K output); Hermes 0.21.5 lists none of them.
      {id: 'claude-opus-5-6', label: 'Claude Opus 5.6', context: 1_000_000, output: 128_000},
      {id: 'claude-opus-5-5', label: 'Claude Opus 5.5', context: 1_000_000, output: 128_000},
      {id: 'claude-sonnet-5-5', label: 'Claude Sonnet 5.5', context: 1_000_000, output: 128_000},
      {id: 'claude-haiku-5-5', label: 'Claude Haiku 5.5', context: 1_000_000, output: 128_000},
    ]},
  {id: 'openai', label: 'OpenAI (GPT)', kind: 'openai', url: 'https://api.openai.com',
    help: 'Uses your company’s OpenAI key.',
    models: [
      // Hermes lists no GPT-6.1 entry; these take the GPT-6 family's 1,050,000 (model_metadata.py) as an
      // assumption to check. The platform family table knows both (workspaces/model_family.py).
      {id: 'gpt-6.1-sol', label: 'GPT-6.1 Sol', context: 1_050_000},
      // GPT-6.2 Sol takes the same assumption. It is not qualified (model_family.py), so it is not first.
      {id: 'gpt-6.2-sol', label: 'GPT-6.2 Sol', context: 1_050_000},
      {id: 'gpt-6.1-terra', label: 'GPT-6.1 Terra', context: 1_050_000},
      {id: 'gpt-6-sol', label: 'GPT-6 Sol', context: 1_050_000},
      {id: 'gpt-6-luna', label: 'GPT-6 Luna', context: 1_050_000},
      {id: 'gpt-6-astra', label: 'GPT-6 Astra', context: 1_050_000},
      // Hermes: gpt-5.6 1,050,000 context (model_metadata.py).
      {id: 'gpt-5.6-sol', label: 'GPT-5.6 Sol', context: 1_050_000},
      {id: 'gpt-5.6-luna', label: 'GPT-5.6 Luna', context: 1_050_000},
      {id: 'gpt-5.5', label: 'GPT-5.5', context: 1_050_000},
    ]},
  {id: 'qwen', label: 'Qwen (Alibaba Cloud)', kind: 'openai', url: 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
    help: 'Alibaba Cloud Model Studio, international. Use a DashScope API key.',
    models: [
      {id: 'qwen3.8-max', label: 'Qwen 3.8 Max', context: 1_000_000, output: 65_536},
      {id: 'qwen3.7-plus', label: 'Qwen 3.7 Plus', context: 1_048_576, output: 65_536},
      {id: 'qwen3-coder-plus', label: 'Qwen 3 Coder Plus', context: 1_000_000, output: 65_536},
    ]},
  {id: 'kimi', label: 'Kimi (Moonshot)', kind: 'openai', url: 'https://api.moonshot.ai/v1',
    help: 'Moonshot AI platform. Use a Moonshot API key.',
    models: [
      {id: 'kimi-k3', label: 'Kimi K3', context: 1_048_576},
      {id: 'kimi-k2.6', label: 'Kimi K2.6', context: 262_144},
    ]},
  {id: 'deepseek', label: 'DeepSeek', kind: 'openai', url: 'https://api.deepseek.com/v1',
    help: 'DeepSeek platform. Use a DeepSeek API key.',
    models: [
      {id: 'deepseek-v4-pro', label: 'DeepSeek V4 Pro', context: 1_000_000},
      {id: 'deepseek-v4-flash', label: 'DeepSeek V4 Flash', context: 1_000_000},
    ]},
  {id: 'bedrock-converse', label: 'AWS Bedrock (IAM / Access Key)', kind: 'bedrock', url: 'https://bedrock-runtime.us-east-1.amazonaws.com',
    help: 'Amazon Bedrock native Converse API using IAM access keys (with optional session token or STS AssumeRole). Change the AWS region if needed.',
    models: [
      {id: 'us.anthropic.claude-sonnet-4-5-20250929-v1:0', label: 'Claude Sonnet 4.5 (US)', context: 200_000, output: 64_000},
      {id: 'us.anthropic.claude-opus-4-6-v1', label: 'Claude Opus 4.6 (US)', context: 1_000_000, output: 128_000},
      {id: 'us.anthropic.claude-haiku-4-5-20251001-v1:0', label: 'Claude Haiku 4.5 (US)', context: 200_000, output: 64_000},
      {id: 'us.amazon.ergo-1.0', label: 'Amazon Ergo 1.0 (US)', context: 1_000_000, output: 131_072},
    ]},
  {id: 'bedrock', label: 'AWS Bedrock (API key)', kind: 'openai', url: 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1',
    help: 'Amazon Bedrock OpenAI-compatible endpoint. Change the AWS region if needed and use a Bedrock API key. The alternative bedrock-mantle.<region>.api.aws/v1 address lists fewer models and may lack newer partner models.',
    models: [
      {id: 'global.amazon.ergo-1.0', label: 'Amazon Ergo 1.0 (Global)', context: 1_000_000, output: 131_072},
      {id: 'us.amazon.ergo-1.0', label: 'Amazon Ergo 1.0 (US)', context: 1_000_000, output: 131_072},
    ]},
  {id: 'openrouter', label: 'OpenRouter', kind: 'openai', url: 'https://openrouter.ai/api/v1',
    help: 'OpenRouter unified API. Use an OpenRouter API key and a provider/model ID.',
    models: [
      {id: 'anthropic/claude-sonnet-4.5', label: 'OpenRouter: Claude Sonnet 4.5', context: 1_000_000, output: 64_000},
      {id: 'openai/gpt-5', label: 'OpenRouter: GPT-5', context: 400_000, output: 128_000},
      {id: 'deepseek/deepseek-v4-pro', label: 'OpenRouter: DeepSeek V4 Pro', context: 1_048_576},
    ]},
  {id: 'dezk-managed-ai', label: 'Dezk Managed AI', kind: 'openai', url: 'https://models.dezk.ai/v1',
    help: 'Dezk Managed AI OpenAI-compatible endpoint. Get an API key at https://console.dezk.ai/managed-ai/portal/ and pick a model from the list or load models from the server.',
    models: [
      {id: 'anthropic/claude-sonnet-5.5', label: 'Claude Sonnet 5.5', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-opus-5.6', label: 'Claude Opus 5.6', context: 1_000_000, output: 128_000},
      {id: 'anthropic/claude-opus-5.5', label: 'Claude Opus 5.5', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-haiku-5.5', label: 'Claude Haiku 5.5', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-sonnet-5.5-beta', label: 'Claude Sonnet 5.5 (Direct Beta)', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-sonnet-5', label: 'Claude Sonnet 5', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-opus-5', label: 'Claude Opus 5', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-sonnet-4.6', label: 'Claude Sonnet 4.6', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-opus-4.8', label: 'Claude Opus 4.8', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-opus-4.7', label: 'Claude Opus 4.7', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-opus-4.6', label: 'Claude Opus 4.6', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-sonnet-4.5', label: 'Claude Sonnet 4.5', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-opus-4.5', label: 'Claude Opus 4.5', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-haiku-4.5', label: 'Claude Haiku 4.5', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-fable-5.2', label: 'Claude Fable 5.2', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-fable-5.1', label: 'Claude Fable 5.1', context: 200_000, output: 64_000},
      {id: 'anthropic/claude-fable-5', label: 'Claude Fable 5', context: 200_000, output: 64_000},
      {id: 'openai/gpt-6.3-astra', label: 'GPT-6.3 Astra (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-6.2-astra', label: 'GPT-6.2 Astra (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-6.2-sol', label: 'GPT-6.2 Sol (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-6.1-sol', label: 'GPT-6.1 Sol (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-6.1-terra', label: 'GPT-6.1 Terra (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-6-astra', label: 'GPT-6 Astra (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-6-luna', label: 'GPT-6 Luna (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-6-sol', label: 'GPT-6 Sol (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-5.6-luna', label: 'GPT-5.6 Luna (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-5.6-sol', label: 'GPT-5.6 Sol (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-5.6-terra', label: 'GPT-5.6 Terra (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-5.5', label: 'GPT-5.5 (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-5.4', label: 'GPT-5.4 (Bedrock)', context: 400_000, output: 128_000},
      {id: 'openai/gpt-oss-120b', label: 'GPT OSS 120B', context: 128_000, output: 16_384},
      {id: 'openai/gpt-oss-20b', label: 'GPT OSS 20B', context: 128_000, output: 16_384},
      {id: 'amazon/nova-2-lite', label: 'Amazon Nova 2 Lite', context: 300_000, output: 10_000},
      {id: 'amazon/nova-pro', label: 'Amazon Nova Pro', context: 300_000, output: 5_000},
      {id: 'amazon/nova-lite', label: 'Amazon Nova Lite', context: 300_000, output: 5_000},
      {id: 'amazon/nova-micro', label: 'Amazon Nova Micro', context: 128_000, output: 5_000},
      {id: 'amazon/ergo-1.0', label: 'Amazon Ergo 1.0', context: 256_000, output: 32_768},
      {id: 'meta/llama-4-maverick', label: 'Llama 4 Maverick 17B', context: 1_000_000, output: 8_192},
      {id: 'meta/llama-4-scout', label: 'Llama 4 Scout 17B', context: 1_000_000, output: 8_192},
      {id: 'meta/llama-3.3-70b', label: 'Llama 3.3 70B Instruct', context: 128_000, output: 8_192},
      {id: 'meta/llama-3.1-70b', label: 'Llama 3.1 70B Instruct', context: 128_000, output: 4_096},
      {id: 'meta/llama-3.1-8b', label: 'Llama 3.1 8B Instruct', context: 128_000, output: 4_096},
      {id: 'deepseek/deepseek-r1', label: 'DeepSeek R1', context: 128_000, output: 16_384},
      {id: 'deepseek/deepseek-v3.2', label: 'DeepSeek V3.2', context: 128_000, output: 16_384},
      {id: 'mistral/mistral-large-3', label: 'Mistral Large 3', context: 256_000, output: 32_768},
      {id: 'mistral/pixtral-large', label: 'Pixtral Large 25.02', context: 128_000, output: 8_192},
      {id: 'mistral/devstral-2-123b', label: 'Devstral 2 123B', context: 256_000, output: 32_768},
      {id: 'mistral/magistral-small', label: 'Magistral Small 2509', context: 128_000, output: 16_384},
      {id: 'mistral/ministral-3-14b', label: 'Ministral 3 14B', context: 128_000, output: 16_384},
      {id: 'mistral/ministral-3-8b', label: 'Ministral 3 8B', context: 128_000, output: 16_384},
      {id: 'mistral/ministral-3-3b', label: 'Ministral 3 3B', context: 128_000, output: 16_384},
      {id: 'xai/grok-4.7', label: 'Grok 4.7', context: 256_000, output: 32_768},
      {id: 'xai/grok-4.6', label: 'Grok 4.6', context: 256_000, output: 32_768},
      {id: 'moonshotai/kimi-k3.1', label: 'Kimi K3.1', context: 256_000, output: 32_768},
      {id: 'moonshotai/kimi-k3', label: 'Kimi K3', context: 256_000, output: 32_768},
      {id: 'moonshotai/kimi-k2.5', label: 'Kimi K2.5', context: 256_000, output: 32_768},
      {id: 'moonshotai/kimi-k2-thinking', label: 'Kimi K2 Thinking', context: 256_000, output: 32_768},
      {id: 'zai/glm-5.4', label: 'GLM 5.4', context: 128_000, output: 16_384},
      {id: 'zai/glm-5.3', label: 'GLM 5.3', context: 128_000, output: 16_384},
      {id: 'zai/glm-5', label: 'GLM 5', context: 128_000, output: 16_384},
      {id: 'zai/glm-4.7', label: 'GLM 4.7', context: 128_000, output: 16_384},
      {id: 'zai/glm-4.7-flash', label: 'GLM 4.7 Flash', context: 128_000, output: 16_384},
      {id: 'qwen/qwen3-coder-next', label: 'Qwen3 Coder Next', context: 256_000, output: 32_768},
      {id: 'qwen/qwen3-coder-30b', label: 'Qwen3 Coder 30B', context: 256_000, output: 32_768},
      {id: 'qwen/qwen3-vl-235b', label: 'Qwen3 VL 235B', context: 128_000, output: 16_384},
      {id: 'qwen/qwen3-next-80b', label: 'Qwen3 Next 80B', context: 128_000, output: 16_384},
      {id: 'qwen/qwen3-32b', label: 'Qwen3 32B', context: 128_000, output: 16_384},
      {id: 'minimax/minimax-m2.5', label: 'MiniMax M2.5', context: 128_000, output: 16_384},
      {id: 'minimax/minimax-m2.1', label: 'MiniMax M2.1', context: 128_000, output: 16_384},
      {id: 'minimax/minimax-m2', label: 'MiniMax M2', context: 128_000, output: 16_384},
      {id: 'nvidia/nemotron-super-3-120b', label: 'Nemotron 3 Super 120B', context: 128_000, output: 16_384},
      {id: 'nvidia/nemotron-nano-3-30b', label: 'Nemotron Nano 3 30B', context: 128_000, output: 16_384},
      {id: 'nvidia/nemotron-nano-12b-v2', label: 'Nemotron Nano 12B v2', context: 128_000, output: 8_192},
      {id: 'nvidia/nemotron-nano-9b-v2', label: 'Nemotron Nano 9B v2', context: 128_000, output: 8_192},
      {id: 'google/gemma-3-27b', label: 'Gemma 3 27B', context: 128_000, output: 8_192},
      {id: 'google/gemma-3-12b', label: 'Gemma 3 12B', context: 128_000, output: 8_192},
      {id: 'google/gemma-3-4b', label: 'Gemma 3 4B', context: 128_000, output: 8_192},
      {id: 'writer/palmyra-x5', label: 'Writer Palmyra X5', context: 1_000_000, output: 16_384},
      {id: 'writer/palmyra-x4', label: 'Writer Palmyra X4', context: 128_000, output: 8_192},
      {id: 'google/gemini-2.5-pro', label: 'Gemini 2.5 Pro', context: 1_048_576, output: 65_536},
      {id: 'google/gemini-2.5-flash', label: 'Gemini 2.5 Flash', context: 1_048_576, output: 65_536},
      {id: 'openai/gpt-6', label: 'GPT-6', context: 400_000, output: 128_000},
      {id: 'openai/gpt-5', label: 'GPT-5', context: 400_000, output: 128_000},
      {id: 'openai/gpt-4o-mini', label: 'GPT-4o mini', context: 128_000, output: 16_384},
    ]},
  {id: 'gemini', label: 'Google Gemini', kind: 'openai', url: 'https://generativelanguage.googleapis.com/v1beta/openai',
    help: 'Google AI Studio OpenAI-compatible endpoint. Use a Gemini API key and a current Gemini model ID.',
    models: []},
  {id: 'groq', label: 'Groq', kind: 'openai', url: 'https://api.groq.com/openai/v1',
    help: 'Groq OpenAI-compatible API. Use a Groq API key and model ID.',
    models: []},
  {id: 'xai', label: 'xAI (Grok)', kind: 'openai', url: 'https://api.x.ai/v1',
    help: 'xAI API platform. Use an xAI API key and model ID.',
    models: []},
  {id: 'mistral', label: 'Mistral', kind: 'openai', url: 'https://api.mistral.ai/v1',
    help: 'Mistral AI platform. Use a Mistral API key and model ID.',
    models: []},
  {id: 'together', label: 'Together AI', kind: 'openai', url: 'https://api.together.xyz/v1',
    help: 'Together AI platform. Use a Together API key and model ID.',
    models: []},
  {id: 'own', label: 'Other OpenAI-compatible or self-hosted server', kind: 'openai', url: '',
    help: 'Any hosted OpenAI-compatible service or a model server your company runs (vLLM, Ollama, llama.cpp). Use its API address and model ID.',
    models: [],
    servers: [
      {kind: 'openai', label: 'OpenAI-compatible API (hosted or vLLM)', url: '', model: ''},
      {kind: 'ollama', label: 'Ollama', url: '', model: ''},
      {kind: 'llama-server', label: 'llama.cpp (llama-server)', url: '', model: ''},
    ]},
];

/** The provider an existing model matches, for an edit; `own` when none does. */
export function providerOf(kind: string, url: string, overrides?: Record<string, string>): string {
  if (kind === 'anthropic') return 'anthropic';
  if (kind === 'bedrock') return 'bedrock-converse';
  if (kind === 'ollama' || kind === 'llama-server') return 'own';
  let parsed: URL;
  try { parsed = new URL(url); } catch { return 'own'; }
  const host = parsed.hostname.toLowerCase();
  if ((host.startsWith('bedrock-mantle.') && host.endsWith('.api.aws'))
      || (host.startsWith('bedrock') && host.endsWith('.amazonaws.com'))) return 'bedrock';
  if (overrides) {
    for (const [id, overrideUrl] of Object.entries(overrides)) {
      if (!overrideUrl) continue;
      try {
        const parsedOverride = new URL(overrideUrl);
        if (parsedOverride.hostname.toLowerCase() === host
            && (!parsedOverride.port || parsedOverride.port === parsed.port)) {
          return id;
        }
      } catch { /* ignore invalid override URL */ }
    }
  }
  const found = MODEL_PROVIDERS.find(item => item.url && new URL(item.url).hostname === host);
  return found ? found.id : 'own';
}

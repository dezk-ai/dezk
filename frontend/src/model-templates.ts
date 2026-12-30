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
export type ModelTemplate = {id: string; label: string; context?: number; output?: number};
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
      {id: 'openai/gpt-5', label: 'OpenRouter: GPT-5', context: 400_000, output: 128_000},
      {id: 'deepseek/deepseek-v4-pro', label: 'OpenRouter: DeepSeek V4 Pro', context: 1_048_576},
    ]},
  {id: 'dezk-managed-ai', label: 'Dezk Managed AI', kind: 'openai', url: 'https://models.dezk.ai/v1',
    help: 'Dezk Managed AI OpenAI-compatible endpoint. Connect your account or load models from the server to see the current catalog.',
    models: []},
  {id: 'gemini', label: 'Google Gemini', kind: 'openai', url: 'https://generativelanguage.googleapis.com/v1beta/openai',
    help: 'Google AI Studio OpenAI-compatible endpoint. Use a Gemini API key and a current Gemini model ID.',
    models: []},
  {id: 'groq', label: 'Groq', kind: 'openai', url: 'https://api.groq.com/openai/v1',
    help: 'Groq OpenAI-compatible API. Use a Groq API key and model ID.',
    models: []},
  {id: 'xai', label: 'xAI (Grok)', kind: 'openai', url: 'https://api.x.ai/v1',
    help: 'xAI API platform. Use an xAI API key and model ID.',
    models: [
      {id: 'grok-4.7', label: 'Grok 4.7', context: 256_000, output: 32_768},
      {id: 'grok-4.6', label: 'Grok 4.6', context: 256_000, output: 32_768},
      {id: 'grok-4.3', label: 'Grok 4.3', context: 1_000_000},
      {id: 'grok-code-fast-1', label: 'Grok Code Fast 1', context: 256_000},
    ]},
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

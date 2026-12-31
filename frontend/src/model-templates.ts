/* Owner, 2026-12-31: supersedes the 2026-11-12 static BYOK model presets.
 * Add model starts from a provider connection preset and loads models live from
 * the provider ("Load models from server"), from the live Dezk Managed AI catalog,
 * or from manual Model ID entry.
 *
 * Sources for API addresses, from pinned Hermes 0.21.5:
 *  - hermes_cli/auth.py (provider table) and hermes_cli/doctor_connectivity.py (Kimi).
 *
 * A preset only fills the provider fields; the server checks every value again,
 * and Test connection proves the model answers. */
export type ModelTemplate = {id: string; label: string; context?: number; output?: number};
export type ModelProvider = {id: string; label: string; kind: string; url: string; help: string;
  servers?: {kind: string; label: string; url: string; model: string}[]};

export const MODEL_PROVIDERS: ModelProvider[] = [
  {id: 'anthropic', label: 'Anthropic (Claude)', kind: 'anthropic', url: 'https://api.anthropic.com',
    help: 'Uses your company’s Anthropic key. Load models from the server or enter a Model ID.'},
  {id: 'openai', label: 'OpenAI (GPT)', kind: 'openai', url: 'https://api.openai.com',
    help: 'Uses your company’s OpenAI key. Load models from the server or enter a Model ID.'},
  {id: 'qwen', label: 'Qwen (Alibaba Cloud)', kind: 'openai', url: 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
    help: 'Alibaba Cloud Model Studio, international. Use a DashScope API key.'},
  {id: 'kimi', label: 'Kimi (Moonshot)', kind: 'openai', url: 'https://api.moonshot.ai/v1',
    help: 'Moonshot AI platform. Use a Moonshot API key.'},
  {id: 'deepseek', label: 'DeepSeek', kind: 'openai', url: 'https://api.deepseek.com/v1',
    help: 'DeepSeek platform. Use a DeepSeek API key.'},
  {id: 'bedrock-converse', label: 'AWS Bedrock (IAM / Access Key)', kind: 'bedrock', url: 'https://bedrock-runtime.us-east-1.amazonaws.com',
    help: 'Amazon Bedrock native Converse API using IAM access keys (with optional session token or STS AssumeRole). Change the AWS region if needed.'},
  {id: 'bedrock', label: 'AWS Bedrock (API key)', kind: 'openai', url: 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1',
    help: 'Amazon Bedrock OpenAI-compatible endpoint. Change the AWS region if needed and use a Bedrock API key. The alternative bedrock-mantle.<region>.api.aws/v1 address lists fewer models and may lack newer partner models.'},
  {id: 'openrouter', label: 'OpenRouter', kind: 'openai', url: 'https://openrouter.ai/api/v1',
    help: 'OpenRouter unified API. Use an OpenRouter API key and a provider/model ID.'},
  {id: 'dezk-managed-ai', label: 'Dezk Managed AI', kind: 'openai', url: 'https://models.dezk.ai/v1',
    help: 'Dezk Managed AI OpenAI-compatible endpoint. Connect your account or load models from the server to see the current catalog.'},
  {id: 'gemini', label: 'Google Gemini', kind: 'openai', url: 'https://generativelanguage.googleapis.com/v1beta/openai',
    help: 'Google AI Studio OpenAI-compatible endpoint. Use a Gemini API key and a current Gemini model ID.'},
  {id: 'groq', label: 'Groq', kind: 'openai', url: 'https://api.groq.com/openai/v1',
    help: 'Groq OpenAI-compatible API. Use a Groq API key and model ID.'},
  {id: 'xai', label: 'xAI (Grok)', kind: 'openai', url: 'https://api.x.ai/v1',
    help: 'xAI API platform. Use an xAI API key and model ID.'},
  {id: 'mistral', label: 'Mistral', kind: 'openai', url: 'https://api.mistral.ai/v1',
    help: 'Mistral AI platform. Use a Mistral API key and model ID.'},
  {id: 'together', label: 'Together AI', kind: 'openai', url: 'https://api.together.xyz/v1',
    help: 'Together AI platform. Use a Together API key and model ID.'},
  {id: 'own', label: 'Other OpenAI-compatible or self-hosted server', kind: 'openai', url: '',
    help: 'Any hosted OpenAI-compatible service or a model server your company runs (vLLM, Ollama, llama.cpp). Use its API address and model ID.',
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

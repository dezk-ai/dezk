import anthropic from './model-logos/anthropic.svg?raw';
import openai from './model-logos/openai.svg?raw';
import qwen from './model-logos/qwen.svg?raw';
import deepseek from './model-logos/deepseek.svg?raw';
import gemini from './model-logos/gemini.svg?raw';
import gemma from './model-logos/gemma.svg?raw';
import meta from './model-logos/meta.svg?raw';
import mistral from './model-logos/mistral.svg?raw';

type Model = {kind?: string; model?: string; baseUrl?: string};
const marks = {
  anthropic: {name: 'Anthropic', svg: anthropic}, openai: {name: 'OpenAI', svg: openai},
  qwen: {name: 'Qwen', svg: qwen}, deepseek: {name: 'DeepSeek', svg: deepseek},
  gemini: {name: 'Gemini', svg: gemini}, gemma: {name: 'Gemma', svg: gemma},
  meta: {name: 'Llama', svg: meta}, mistral: {name: 'Mistral', svg: mistral},
};
function brand({kind, model = '', baseUrl}: Model): keyof typeof marks | null {
  const id = model.toLowerCase().replaceAll('\\', '/');
  // A compatible API server does not identify its model's family.
  if (/(^|[/])deepseek(?:[-_.:/]|\d|$)/.test(id)) return 'deepseek';
  if (/(^|[/])qwen(?:[-_.:/]|\d|$)/.test(id)) return 'qwen';
  if (/(^|[/])gemini(?:[-_.:/]|\d|$)/.test(id)) return 'gemini';
  if (/(^|[/])gemma(?:[-_.:/]|\d|$)/.test(id)) return 'gemma';
  if (/(^|[/])(?:meta-)?llama(?:[-_.:/]|\d|$)/.test(id)) return 'meta';
  if (/(^|[/])(?:mistral|mixtral)(?:[-_.:/]|\d|$)/.test(id)) return 'mistral';
  if (kind === 'anthropic' || /(^|[/.])claude[-_.]/.test(id)) return 'anthropic';
  if (/(^|[/])(?:gpt[-_.]|o[1-9](?:[-_.]|$))/.test(id)
      || kind === 'openai' && baseUrl?.replace(/\/$/, '') === 'https://api.openai.com') return 'openai';
  return null;
}
export const hasModelLogo = (model: Model) => brand(model) !== null;
export function ModelLogo(model: Model) {
  const key = brand(model);
  if (!key) return null;
  const mark = marks[key];
  // Only the checked-in, reviewed SVG assets reach this HTML sink.
  return <span className="model-logo" role="img" aria-label={`${mark.name} model family`}
    title={`${mark.name} model family`} dangerouslySetInnerHTML={{__html: mark.svg.replace(/<title>[^<]*<\/title>/g, '')}}/>;
}

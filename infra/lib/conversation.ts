import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const sharedConversationFile = join(__dirname, '../../protocol/conversations/settings.json');

type LanguageModel = { modelId: string };
type Patience = { seconds: number } | { after: string; plusSeconds: number };
type EquityResearchModel = { status: string; modelId: string; maxTokens: number };
type EquityResearchModels = {
  statuses: Record<string, string>;
  default: string;
  models: Record<string, EquityResearchModel>;
};
type Conversation = {
  equityResearchModels: EquityResearchModels;
  languageModel: LanguageModel;
  patience: Record<string, Patience>;
  preferences: { namespace: string };
};

const conversation = JSON.parse(readFileSync(sharedConversationFile, 'utf8')) as Conversation;

export function languageModelId(): string {
  const { modelId } = conversation.languageModel;
  if (typeof modelId !== 'string' || modelId.trim() === '')
    throw new Error(`${sharedConversationFile}: languageModel needs a modelId`);
  return modelId;
}

export function preferencesNamespace(): string {
  const { namespace } = conversation.preferences;
  if (typeof namespace !== 'string' || !namespace.includes('{actorId}'))
    throw new Error(`${sharedConversationFile}: preferences needs a namespace with {actorId} in it`);
  return namespace;
}

export function patienceSeconds(name: string): number {
  let [part, total] = [name, 0];
  for (let hops = 0; hops <= Object.keys(conversation.patience).length; hops++) {
    const patience = conversation.patience[part];
    if ('seconds' in patience) return total + patience.seconds;
    if (!(patience.plusSeconds > 0))
      throw new Error(`${sharedConversationFile}: ${part} must outlast ${patience.after}`);
    [part, total] = [patience.after, total + patience.plusSeconds];
  }
  throw new Error(`${sharedConversationFile}: the patience of ${name} depends on itself`);
}

export function equityResearchModelsInUse(): Record<string, EquityResearchModel> {
  const { statuses, default: defaultModel, models } = conversation.equityResearchModels;
  const problems = Object.entries(models)
    .filter(([, model]) => !(model.status in statuses))
    .map(([alias, model]) => `${alias} has the status ${model.status}, not one of ${Object.keys(statuses)}`);
  problems.push(
    ...Object.entries(models)
      .filter(([, model]) => typeof model.modelId !== 'string' || !Number.isInteger(model.maxTokens))
      .map(([alias]) => `${alias} needs a modelId and a whole number of maxTokens`)
  );
  const inUse = Object.fromEntries(Object.entries(models).filter(([, model]) => model.status === 'inUse'));
  if (!(defaultModel in inUse)) problems.push(`the default ${defaultModel} must be one of the models in use`);
  if (problems.length > 0) throw new Error(`${sharedConversationFile}: ${problems.join('; ')}`);
  return inUse;
}

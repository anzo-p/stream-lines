import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const sharedConversationFile = join(__dirname, '../../protocol/json-schema/conversation.json');

type ChatModel = { modelId: string };
type Patience = { seconds: number } | { after: string; plusSeconds: number };
type TugModel = { status: string; modelId: string; maxTokens: number };
type TugModels = { statuses: Record<string, string>; default: string; models: Record<string, TugModel> };
type Conversation = { chatModel: ChatModel; patience: Record<string, Patience>; tugModels: TugModels };

const conversation = JSON.parse(readFileSync(sharedConversationFile, 'utf8')) as Conversation;

export function bedrockChatModelId(): string {
  const { modelId } = conversation.chatModel;
  if (typeof modelId !== 'string' || modelId.trim() === '')
    throw new Error(`${sharedConversationFile}: chatModel needs a modelId`);
  return modelId;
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

export function tugModelsInUse(): Record<string, TugModel> {
  const { statuses, default: defaultModel, models } = conversation.tugModels;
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

import * as cdk from 'aws-cdk-lib';
import * as agentcore from 'aws-cdk-lib/aws-bedrockagentcore';
import { preferencesNamespace } from '../conversation';

// The shortest that AgentCore allows. The questions and answers are needed only until AgentCore has
// noted the preferences in them.
const keptQuestionDays = 7;
// As long as Brook keeps a conversation.
const keptPreferenceDays = 90;

export function addEquityResearchPreferences(stack: cdk.Stack): agentcore.CfnMemory {
  return new agentcore.CfnMemory(stack, 'EquityResearchPreferences', {
    description: 'The preferences that AgentCore notes from the equity research questions and answers of each user',
    eventExpiryDuration: keptQuestionDays,
    memoryStrategies: [
      {
        userPreferenceMemoryStrategy: {
          name: 'preferences',
          namespaceTemplates: [preferencesNamespace()],
          recordExpirySpecification: { recordExpiryDurationDays: keptPreferenceDays }
        }
      }
    ],
    name: 'equity_research_preferences'
  });
}

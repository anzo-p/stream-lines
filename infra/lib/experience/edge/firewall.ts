import * as wafv2 from 'aws-cdk-lib/aws-wafv2';
import { Construct } from 'constructs';

const conversationsRoute = '/v1/conversations';
const sharedAnswersRoute = '/v1/shared-answers';
export const brookPublicRoutes = ['/v1/language-model', '/v1/equity-research', '/v1/equity-research/suggestions'];
export const signInRoutes = ['/oauth2/token', '/oauth2/revoke'];
const requestsPerIpPerFiveMinutes = 30;
const conversationRequestsPerIpPerFiveMinutes = 300;

const visibility = (metricName: string): wafv2.CfnWebACL.VisibilityConfigProperty => ({
  cloudWatchMetricsEnabled: true,
  metricName,
  sampledRequestsEnabled: true
});

const matches = (
  fieldToMatch: wafv2.CfnWebACL.FieldToMatchProperty,
  positionalConstraint: 'EXACTLY' | 'STARTS_WITH',
  searchString: string,
  transformation: 'NONE' | 'LOWERCASE' = 'NONE'
): wafv2.CfnWebACL.StatementProperty => ({
  byteMatchStatement: {
    fieldToMatch,
    positionalConstraint,
    searchString,
    textTransformations: [{ priority: 0, type: transformation }]
  }
});

const isMethod = (method: string) => matches({ method: {} }, 'EXACTLY', method);
const toBrook = matches({ uriPath: {} }, 'STARTS_WITH', '/v1/');
const toConversationsOrSharedAnswers: wafv2.CfnWebACL.StatementProperty = {
  orStatement: {
    statements: [conversationsRoute, sharedAnswersRoute].map((route) => matches({ uriPath: {} }, 'STARTS_WITH', route))
  }
};
const toSignIn = matches({ uriPath: {} }, 'STARTS_WITH', '/oauth2/');
const toBrookOrSignIn: wafv2.CfnWebACL.StatementProperty = { orStatement: { statements: [toBrook, toSignIn] } };

const postTo = (route: string): wafv2.CfnWebACL.StatementProperty => ({
  andStatement: { statements: [isMethod('POST'), matches({ uriPath: {} }, 'EXACTLY', route)] }
});

const toModelsOrSignIn: wafv2.CfnWebACL.StatementProperty = {
  andStatement: { statements: [toBrookOrSignIn, { notStatement: { statement: toConversationsOrSharedAnswers } }] }
};

const listOfConversations: wafv2.CfnWebACL.StatementProperty = {
  andStatement: { statements: [isMethod('GET'), matches({ uriPath: {} }, 'EXACTLY', conversationsRoute)] }
};

const useOfOneConversation: wafv2.CfnWebACL.StatementProperty = {
  andStatement: {
    statements: [
      { orStatement: { statements: ['GET', 'PUT', 'DELETE'].map(isMethod) } },
      matches({ uriPath: {} }, 'STARTS_WITH', `${conversationsRoute}/`)
    ]
  }
};

const useOfOneSharedAnswer: wafv2.CfnWebACL.StatementProperty = {
  andStatement: {
    statements: [
      { orStatement: { statements: ['GET', 'DELETE'].map(isMethod) } },
      matches({ uriPath: {} }, 'STARTS_WITH', `${sharedAnswersRoute}/`)
    ]
  }
};

const readsOfBridge = (bridgeDomainName: string): wafv2.CfnWebACL.StatementProperty => ({
  andStatement: {
    statements: [
      { orStatement: { statements: [isMethod('GET'), isMethod('HEAD')] } },
      // CDK passes singleHeader through as written, and CloudFormation wants Name.
      matches({ singleHeader: { Name: 'host' } }, 'EXACTLY', bridgeDomainName, 'LOWERCASE'),
      { notStatement: { statement: toBrookOrSignIn } }
    ]
  }
});

interface FirewallProps {
  bridgeDomainName: string;
}

export class Firewall extends Construct {
  readonly webAclArn: string;

  constructor(scope: Construct, id: string, { bridgeDomainName }: FirewallProps) {
    super(scope, id);

    const webAcl = new wafv2.CfnWebACL(this, 'WebAcl', {
      defaultAction: { allow: {} },
      rules: [
        {
          action: { block: { customResponse: { responseCode: 429 } } },
          name: 'RequestsPerIp',
          priority: 0,
          statement: {
            rateBasedStatement: {
              aggregateKeyType: 'IP',
              evaluationWindowSec: 300,
              limit: requestsPerIpPerFiveMinutes,
              scopeDownStatement: toModelsOrSignIn
            }
          },
          visibilityConfig: visibility('brook-requests-per-ip')
        },
        {
          action: { block: { customResponse: { responseCode: 429 } } },
          name: 'ConversationRequestsPerIp',
          priority: 2,
          statement: {
            rateBasedStatement: {
              aggregateKeyType: 'IP',
              evaluationWindowSec: 300,
              limit: conversationRequestsPerIpPerFiveMinutes,
              scopeDownStatement: toConversationsOrSharedAnswers
            }
          },
          visibilityConfig: visibility('brook-conversation-requests-per-ip')
        },
        {
          action: { block: {} },
          name: 'OnlyPublicRoutes',
          priority: 1,
          statement: {
            notStatement: {
              statement: {
                orStatement: {
                  statements: [
                    ...brookPublicRoutes.map(postTo),
                    ...signInRoutes.map(postTo),
                    listOfConversations,
                    useOfOneConversation,
                    postTo(sharedAnswersRoute),
                    useOfOneSharedAnswer,
                    readsOfBridge(bridgeDomainName)
                  ]
                }
              }
            }
          },
          visibilityConfig: visibility('brook-only-public-routes')
        }
      ],
      scope: 'CLOUDFRONT',
      visibilityConfig: visibility('brook')
    });
    this.webAclArn = webAcl.attrArn;
  }
}

import * as wafv2 from 'aws-cdk-lib/aws-wafv2';
import { Construct } from 'constructs';

export const brookPublicRoutes = ['/v1/chat', '/v1/market-data/chat'];
const requestsPerIpPerFiveMinutes = 30;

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

const postTo = (route: string): wafv2.CfnWebACL.StatementProperty => ({
  andStatement: { statements: [isMethod('POST'), matches({ uriPath: {} }, 'EXACTLY', route)] }
});

/** Bridge's page and its files: reads at Bridge's address, outside Brook's routes. */
const readsOfBridge = (bridgeDomainName: string): wafv2.CfnWebACL.StatementProperty => ({
  andStatement: {
    statements: [
      { orStatement: { statements: [isMethod('GET'), isMethod('HEAD')] } },
      // CDK passes singleHeader through as written, and CloudFormation wants Name.
      matches({ singleHeader: { Name: 'host' } }, 'EXACTLY', bridgeDomainName, 'LOWERCASE'),
      { notStatement: { statement: toBrook } }
    ]
  }
});

interface FirewallProps {
  bridgeDomainName: string;
}

/**
 * The web ACL in front of both CloudFront distributions: a rate limit per IP address on Brook's routes, and
 * only POSTs to Brook's public routes or reads of Bridge's page. The CloudFront flat-rate Free plan refused this
 * web ACL, so it is pay-as-you-go: one web ACL, whatever the number of distributions.
 */
export class Firewall extends Construct {
  readonly webAclArn: string;

  constructor(scope: Construct, id: string, { bridgeDomainName }: FirewallProps) {
    super(scope, id);

    const webAcl = new wafv2.CfnWebACL(this, 'WebAcl', {
      scope: 'CLOUDFRONT',
      defaultAction: { allow: {} },
      visibilityConfig: visibility('brook'),
      rules: [
        {
          name: 'RequestsPerIp',
          priority: 0,
          action: { block: { customResponse: { responseCode: 429 } } },
          statement: {
            rateBasedStatement: {
              aggregateKeyType: 'IP',
              evaluationWindowSec: 300,
              limit: requestsPerIpPerFiveMinutes,
              scopeDownStatement: toBrook
            }
          },
          visibilityConfig: visibility('brook-requests-per-ip')
        },
        {
          name: 'OnlyPublicRoutes',
          priority: 1,
          action: { block: {} },
          statement: {
            notStatement: {
              statement: {
                orStatement: { statements: [...brookPublicRoutes.map(postTo), readsOfBridge(bridgeDomainName)] }
              }
            }
          },
          visibilityConfig: visibility('brook-only-public-routes')
        }
      ]
    });
    this.webAclArn = webAcl.attrArn;
  }
}

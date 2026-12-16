import * as wafv2 from 'aws-cdk-lib/aws-wafv2';
import { Construct } from 'constructs';

// The routes of brook/src/http. The firewall blocks every other request before it reaches Lambda.
export const brookPublicRoutes = ['/v1/chat', '/v1/market-data/chat'];
const requestsPerIpPerFiveMinutes = 30;

const visibility = (metricName: string): wafv2.CfnWebACL.VisibilityConfigProperty => ({
  cloudWatchMetricsEnabled: true,
  metricName,
  sampledRequestsEnabled: true
});

const matches = (
  fieldToMatch: wafv2.CfnWebACL.FieldToMatchProperty,
  positionalConstraint: 'EXACTLY',
  searchString: string
): wafv2.CfnWebACL.StatementProperty => ({
  byteMatchStatement: {
    fieldToMatch,
    positionalConstraint,
    searchString,
    textTransformations: [{ priority: 0, type: 'NONE' }]
  }
});

const postTo = (route: string): wafv2.CfnWebACL.StatementProperty => ({
  andStatement: {
    statements: [matches({ method: {} }, 'EXACTLY', 'POST'), matches({ uriPath: {} }, 'EXACTLY', route)]
  }
});

/**
 * The web ACL in front of CloudFront: a rate limit per IP address, and only POSTs to Brook's public routes.
 * The CloudFront flat-rate Free plan refused this web ACL, so it is pay-as-you-go.
 */
export class Firewall extends Construct {
  readonly webAclArn: string;

  constructor(scope: Construct, id: string) {
    super(scope, id);

    const webAcl = new wafv2.CfnWebACL(this, 'WebAcl', {
      scope: 'CLOUDFRONT',
      defaultAction: { allow: {} },
      visibilityConfig: visibility('brook'),
      rules: [
        {
          name: 'RequestsPerIp',
          priority: 0,
          action: { block: {} },
          statement: {
            rateBasedStatement: {
              aggregateKeyType: 'IP',
              evaluationWindowSec: 300,
              limit: requestsPerIpPerFiveMinutes
            }
          },
          visibilityConfig: visibility('brook-requests-per-ip')
        },
        {
          name: 'OnlyPostToPublicRoutes',
          priority: 1,
          action: { block: {} },
          statement: { notStatement: { statement: { orStatement: { statements: brookPublicRoutes.map(postTo) } } } },
          visibilityConfig: visibility('brook-only-post-to-public-routes')
        }
      ]
    });
    this.webAclArn = webAcl.attrArn;
  }
}

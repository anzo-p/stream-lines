import * as cdk from 'aws-cdk-lib';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as route53 from 'aws-cdk-lib/aws-route53';
import * as wafv2 from 'aws-cdk-lib/aws-wafv2';
import { Construct } from 'constructs';
import { BrookSettings } from '../settings';

interface BrookEdgeStackProps extends cdk.StackProps {
  settings: BrookSettings;
}

// The routes of brook/src/http. WAF blocks every other request before it reaches Lambda.
export const brookPublicRoutes = ['/v1/chat', '/v1/market-data/chat'];
const requestsPerIpPerFiveMinutes = 30;

/**
 * What CloudFront needs from us-east-1: the certificate and the web ACL.
 * The CloudFront flat-rate Free plan allows at most five rules and no rule groups.
 */
export class BrookEdgeStack extends cdk.Stack {
  readonly certificate: acm.ICertificate;
  readonly webAclArn: string;

  constructor(scope: Construct, id: string, props: BrookEdgeStackProps) {
    super(scope, id, props);

    const { domainName, hostedZoneName } = props.settings;
    const zone = route53.HostedZone.fromLookup(this, 'Zone', { domainName: hostedZoneName });

    const onlyAmazonIssuesCertificates = new route53.CaaRecord(this, 'CertificateAuthority', {
      zone,
      recordName: domainName,
      values: [{ flag: 0, tag: route53.CaaTag.ISSUE, value: 'amazon.com' }]
    });

    const certificate = new acm.Certificate(this, 'Certificate', {
      domainName,
      validation: acm.CertificateValidation.fromDns(zone)
    });
    certificate.node.addDependency(onlyAmazonIssuesCertificates);
    this.certificate = certificate;

    const visibility = (metricName: string): wafv2.CfnWebACL.VisibilityConfigProperty => ({
      cloudWatchMetricsEnabled: true,
      metricName,
      sampledRequestsEnabled: true
    });
    const matches = (
      fieldToMatch: wafv2.CfnWebACL.FieldToMatchProperty,
      positionalConstraint: 'EXACTLY' | 'STARTS_WITH',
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
        },
        {
          name: 'BearerTokenRequired',
          priority: 2,
          action: { block: {} },
          statement: {
            notStatement: { statement: matches({ singleHeader: { Name: 'authorization' } }, 'STARTS_WITH', 'Bearer ') }
          },
          visibilityConfig: visibility('brook-bearer-token-required')
        }
      ]
    });
    this.webAclArn = webAcl.attrArn;
  }
}

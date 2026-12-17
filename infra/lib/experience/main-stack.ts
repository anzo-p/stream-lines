import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as route53 from 'aws-cdk-lib/aws-route53';
import * as targets from 'aws-cdk-lib/aws-route53-targets';
import { Construct } from 'constructs';
import { BrookSettings } from '../settings';
import { addBridge } from './bridge';
import { addBrook } from './brook';
import { EdgeStack } from './edge-stack';

interface ExperienceStackProps extends cdk.StackProps {
  edge: EdgeStack;
  settings: BrookSettings;
}

/**
 * The public face: Brook on Lambda behind CloudFront, and Bridge's page, which reaches Brook at its own address.
 * Stays up apart from Services: while Tug is down, Brook replies that it is offline.
 */
export class ExperienceStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: ExperienceStackProps) {
    super(scope, id, props);

    const { edge, settings } = props;
    const sharedDistributionProps = {
      enableIpv6: true,
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      minimumProtocolVersion: cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
      webAclId: edge.webAclArn
    };

    const brook = addBrook(this, { edge, settings, sharedDistributionProps });
    const bridge = addBridge(this, { edge, settings, sharedDistributionProps, toBrook: brook.toBrook });

    const zone = route53.HostedZone.fromLookup(this, 'Zone', { domainName: settings.hostedZoneName });
    for (const [id, site, domainName] of [
      ['', brook.distribution, settings.domainName],
      ['Bridge', bridge, settings.bridgeDomainName]
    ] as const) {
      const alias = route53.RecordTarget.fromAlias(new targets.CloudFrontTarget(site));
      new route53.ARecord(this, `${id}Ipv4`, { zone, recordName: domainName, target: alias });
      new route53.AaaaRecord(this, `${id}Ipv6`, { zone, recordName: domainName, target: alias });
    }

    new cdk.CfnOutput(this, 'Url', { value: `https://${settings.domainName}` });
    new cdk.CfnOutput(this, 'BridgeUrl', { value: `https://${settings.bridgeDomainName}` });
  }
}

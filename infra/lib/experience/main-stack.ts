import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as route53 from 'aws-cdk-lib/aws-route53';
import * as targets from 'aws-cdk-lib/aws-route53-targets';
import { Construct } from 'constructs';
import { LakeStack } from '../lake/main-stack';
import { BrookSettings, TugSettings } from '../settings';
import { addAuth } from './auth';
import { addBridge } from './bridge/bridge';
import { addBrook } from './brook/brook';
import { EdgeStack } from './edge-stack';
import { addEquityResearchPreferences } from './equity-research-preferences';
import { Tug } from './tug';

interface ExperienceStackProps extends cdk.StackProps {
  edge: EdgeStack;
  lake: LakeStack;
  settings: BrookSettings;
  tugSettings: TugSettings;
}

export class ExperienceStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: ExperienceStackProps) {
    super(scope, id, props);

    const { edge, lake, settings, tugSettings } = props;
    const sharedDistributionProps = {
      enableIpv6: true,
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      minimumProtocolVersion: cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
      webAclId: edge.webAclArn
    };

    const preferences = addEquityResearchPreferences(this);
    const tug = new Tug(this, 'Tug', { lake, preferences, settings: tugSettings });
    const auth = addAuth(this, settings);
    const toBrook = addBrook(this, { preferences, tokens: auth.tokens, users: auth.users });
    const bridge = addBridge(this, {
      edge,
      settings,
      sharedDistributionProps,
      signIn: auth.signIn,
      toBrook
    });

    const zone = route53.HostedZone.fromLookup(this, 'Zone', { domainName: settings.hostedZoneName });
    const toBridge = route53.RecordTarget.fromAlias(new targets.CloudFrontTarget(bridge));
    new route53.ARecord(this, 'BridgeIpv4', { recordName: settings.bridgeDomainName, target: toBridge, zone });
    new route53.AaaaRecord(this, 'BridgeIpv6', { recordName: settings.bridgeDomainName, target: toBridge, zone });

    new cdk.CfnOutput(this, 'BridgeUrl', { value: `https://${settings.bridgeDomainName}` });
    new cdk.CfnOutput(this, 'TugRuntimeArn', { value: tug.runtimeArn });
  }
}

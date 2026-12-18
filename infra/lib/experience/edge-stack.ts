import * as cdk from 'aws-cdk-lib';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as route53 from 'aws-cdk-lib/aws-route53';
import { Construct } from 'constructs';
import { BrookSettings } from '../settings';
import { DomainCertificate } from './edge/certificate';
import { Firewall } from './edge/firewall';

interface EdgeStackProps extends cdk.StackProps {
  settings: BrookSettings;
}

export class EdgeStack extends cdk.Stack {
  readonly bridgeCertificate: acm.ICertificate;
  readonly webAclArn: string;

  constructor(scope: Construct, id: string, props: EdgeStackProps) {
    super(scope, id, props);

    const { bridgeDomainName, hostedZoneName } = props.settings;
    const zone = route53.HostedZone.fromLookup(this, 'Zone', { domainName: hostedZoneName });
    const onlyAmazonIssuesCertificatesInTheZone = new route53.CaaAmazonRecord(this, 'CertificateAuthority', { zone });

    const bridgeDomain = new DomainCertificate(this, 'BridgeDomain', { domainName: bridgeDomainName, zone });
    bridgeDomain.node.addDependency(onlyAmazonIssuesCertificatesInTheZone);
    this.bridgeCertificate = bridgeDomain.certificate;
    this.webAclArn = new Firewall(this, 'Firewall', { bridgeDomainName }).webAclArn;
  }
}

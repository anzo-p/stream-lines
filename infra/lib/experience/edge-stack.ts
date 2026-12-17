import * as cdk from 'aws-cdk-lib';
import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import { Construct } from 'constructs';
import { BrookSettings } from '../settings';
import { DomainCertificate } from './edge/certificate';
import { Firewall } from './edge/firewall';

interface EdgeStackProps extends cdk.StackProps {
  settings: BrookSettings;
}

/** What CloudFront needs from us-east-1: the certificates of Brook and Bridge, and the firewall of both. */
export class EdgeStack extends cdk.Stack {
  readonly certificate: acm.ICertificate;
  readonly bridgeCertificate: acm.ICertificate;
  readonly webAclArn: string;

  constructor(scope: Construct, id: string, props: EdgeStackProps) {
    super(scope, id, props);

    const { bridgeDomainName, domainName, hostedZoneName } = props.settings;
    this.certificate = new DomainCertificate(this, 'Domain', { domainName, hostedZoneName }).certificate;
    this.bridgeCertificate = new DomainCertificate(this, 'BridgeDomain', {
      domainName: bridgeDomainName,
      hostedZoneName
    }).certificate;
    this.webAclArn = new Firewall(this, 'Firewall', { bridgeDomainName }).webAclArn;
  }
}

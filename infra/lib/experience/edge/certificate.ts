import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as route53 from 'aws-cdk-lib/aws-route53';
import { Construct } from 'constructs';

interface DomainCertificateProps {
  domainName: string;
  zone: route53.IHostedZone;
}

export class DomainCertificate extends Construct {
  readonly certificate: acm.ICertificate;

  constructor(scope: Construct, id: string, { domainName, zone }: DomainCertificateProps) {
    super(scope, id);

    this.certificate = new acm.Certificate(this, 'Certificate', {
      domainName,
      validation: acm.CertificateValidation.fromDns(zone)
    });
  }
}

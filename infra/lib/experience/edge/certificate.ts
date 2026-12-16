import * as acm from 'aws-cdk-lib/aws-certificatemanager';
import * as route53 from 'aws-cdk-lib/aws-route53';
import { Construct } from 'constructs';

interface DomainCertificateProps {
  domainName: string;
  hostedZoneName: string;
}

/** The HTTPS certificate of the domain, which only Amazon may issue. */
export class DomainCertificate extends Construct {
  readonly certificate: acm.ICertificate;

  constructor(scope: Construct, id: string, { domainName, hostedZoneName }: DomainCertificateProps) {
    super(scope, id);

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
  }
}

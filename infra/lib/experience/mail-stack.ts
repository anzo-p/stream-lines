import * as cdk from 'aws-cdk-lib';
import * as route53 from 'aws-cdk-lib/aws-route53';
import * as ses from 'aws-cdk-lib/aws-ses';
import { Construct } from 'constructs';
import { BrookSettings } from '../settings';

interface MailStackProps extends cdk.StackProps {
  settings: BrookSettings;
}

export class MailStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: MailStackProps) {
    super(scope, id, props);

    const zone = route53.HostedZone.fromLookup(this, 'Zone', { domainName: props.settings.hostedZoneName });
    new ses.EmailIdentity(this, 'Domain', { identity: ses.Identity.publicHostedZone(zone) });

    new route53.TxtRecord(this, 'RejectMailWithoutTheDomainsSignature', {
      zone,
      recordName: '_dmarc',
      values: ['v=DMARC1; p=reject']
    });
    new route53.TxtRecord(this, 'NoServerSendsAsTheDomain', { zone, values: ['v=spf1 -all'] });
    new route53.MxRecord(this, 'TheDomainReceivesNoMail', { zone, values: [{ priority: 0, hostName: '.' }] });
  }
}

import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Construct } from 'constructs';

/*
  The InfluxDB machine has no internet. On its first start it pulls its image and reads its init secrets
  through these endpoints, which cost by the hour. Packages and image layers come through the free S3 endpoint.
*/

export type InterfaceEndpointsStackProps = cdk.NestedStackProps & {
  influxSecurityGroup: ec2.ISecurityGroup;
  vpc: ec2.IVpc;
};

export class InterfaceEndpointsStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: InterfaceEndpointsStackProps) {
    super(scope, id, props);

    const { influxSecurityGroup, vpc } = props;

    const endpointSecurityGroup = new ec2.SecurityGroup(this, 'EndpointSecurityGroup', {
      allowAllOutbound: false,
      vpc
    });
    endpointSecurityGroup.connections.allowFrom(influxSecurityGroup, ec2.Port.tcp(443), 'InfluxDB to AWS services');

    [
      { id: 'EcrApiEndpoint', service: ec2.InterfaceVpcEndpointAwsService.ECR },
      { id: 'EcrDockerEndpoint', service: ec2.InterfaceVpcEndpointAwsService.ECR_DOCKER },
      { id: 'SecretsManagerEndpoint', service: ec2.InterfaceVpcEndpointAwsService.SECRETS_MANAGER }
    ].forEach(({ id, service }) => {
      const endpoint = new ec2.InterfaceVpcEndpoint(this, id, {
        privateDnsEnabled: true,
        securityGroups: [endpointSecurityGroup],
        service,
        subnets: { subnetType: ec2.SubnetType.PRIVATE_ISOLATED },
        vpc
      });
      cdk.Tags.of(endpoint).add('Name', id);
    });
  }
}

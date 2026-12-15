import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Construct } from 'constructs';

export type BastionStackProps = cdk.NestedStackProps & {
  machineImage: ec2.IMachineImage;
  securityGroup: ec2.ISecurityGroup;
  vpc: ec2.IVpc;
};

export class BastionStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: BastionStackProps) {
    super(scope, id, props);

    const { machineImage, securityGroup, vpc } = props;

    const bastionInstance = new ec2.Instance(this, 'BastionHost', {
      instanceType: new ec2.InstanceType('t4g.nano'),
      machineImage,
      securityGroup,
      ssmSessionPermissions: true,
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC }
    });

    cdk.Tags.of(bastionInstance).add('Name', 'influx-ssh-bastion');
  }
}

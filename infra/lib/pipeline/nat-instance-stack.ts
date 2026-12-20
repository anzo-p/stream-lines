import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Construct } from 'constructs';

export type NatInstanceStackProps = cdk.NestedStackProps & {
  internetPort: ec2.Port;
  vpc: ec2.IVpc;
};

const forwardToInternet = [
  'set -e',
  'dnf install -y aws-cfn-bootstrap iptables-services',
  'systemctl enable --now iptables',
  "echo 'net.ipv4.ip_forward = 1' > /etc/sysctl.d/90-nat.conf",
  'sysctl -p /etc/sysctl.d/90-nat.conf',
  `iptables -t nat -A POSTROUTING -o "$(ip route show default | awk '{ print $5 }')" -j MASQUERADE`,
  'iptables -F FORWARD',
  'iptables-save > /etc/sysconfig/iptables'
];

export class NatInstanceStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: NatInstanceStackProps) {
    super(scope, id, props);

    const { internetPort, vpc } = props;

    const securityGroup = new ec2.SecurityGroup(this, 'NatSecurityGroup', { allowAllOutbound: false, vpc });
    securityGroup.addEgressRule(ec2.Peer.anyIpv4(), internetPort, 'To internet');

    const userData = ec2.UserData.forLinux();
    userData.addCommands(...forwardToInternet);

    const natInstance = new ec2.Instance(this, 'NatInstance', {
      associatePublicIpAddress: true,
      instanceType: new ec2.InstanceType('t4g.micro'),
      machineImage: ec2.MachineImage.latestAmazonLinux2023({ cpuType: ec2.AmazonLinuxCpuType.ARM_64 }),
      requireImdsv2: true,
      resourceSignalTimeout: cdk.Duration.minutes(10),
      securityGroup,
      sourceDestCheck: false,
      userData,
      userDataCausesReplacement: true,
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC }
    });

    userData.addSignalOnExitCommand(natInstance);
    cdk.Tags.of(natInstance).add('Name', 'pipeline-nat');

    for (const subnet of vpc.privateSubnets) {
      securityGroup.addIngressRule(ec2.Peer.ipv4(subnet.ipv4CidrBlock), internetPort, `From ${subnet.node.id}`);
      new ec2.CfnRoute(this, `NatRoute${subnet.node.id}`, {
        destinationCidrBlock: '0.0.0.0/0',
        instanceId: natInstance.instanceId,
        routeTableId: subnet.routeTable.routeTableId
      });
    }
  }
}

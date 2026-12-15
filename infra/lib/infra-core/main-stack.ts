import * as cdk from 'aws-cdk-lib';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import { Construct } from 'constructs';
import { BastionStack } from './bastion-stack';
import { EcsClusterStack } from './ecs-cluster-stack';
import { InfluxDbStack } from './influxdb-stack';
import { InterfaceEndpointsStack } from './endpoints-stack';
import { VpcStack } from './vpc-stack';
import { InfraCoreSettings } from '../settings';

interface InfraCoreStackProps extends cdk.StackProps {
  settings: InfraCoreSettings;
}

export class InfraCoreStack extends cdk.Stack {
  readonly ecsCluster: ecs.Cluster;
  readonly vpc: ec2.Vpc;

  constructor(scope: Construct, id: string, props: InfraCoreStackProps) {
    super(scope, id, props);

    const { settings } = props;

    this.vpc = new VpcStack(this, 'VpcStack').vpc;

    if (this.node.tryGetContext('enableIEndpoints') === 'true') {
      new InterfaceEndpointsStack(this, 'InterfaceEndpointsStack', this.vpc);
    }

    this.ecsCluster = new EcsClusterStack(this, 'EcsClusterStack', this.vpc, settings.privateNamespace).ecsCluster;

    const bastionSg = new ec2.SecurityGroup(this, 'BastionSecurityGroup', { vpc: this.vpc, allowAllOutbound: false });
    const influxSg = new ec2.SecurityGroup(this, 'InfluxDbSecurityGroup', { vpc: this.vpc, allowAllOutbound: false });

    [bastionSg, influxSg].forEach((sg) => {
      sg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.tcp(443), `${sg.node.id} to internet`);
    });

    [
      { port: ec2.Port.tcp(22), description: `${bastionSg.node.id} to machine running influxDB` },
      {
        port: ec2.Port.tcp(settings.influx.port),
        description: `${bastionSg.node.id} to Influx DB instance`
      }
    ].forEach(({ port, description }) => {
      influxSg.connections.allowFrom(bastionSg, port, description);
    });

    const ssmRole = new iam.Role(this, 'Ec2SsmRole', {
      assumedBy: new iam.ServicePrincipal('ec2.amazonaws.com')
    });

    ['AmazonEC2ContainerRegistryReadOnly', 'AmazonSSMManagedInstanceCore', 'CloudWatchAgentServerPolicy'].forEach(
      (policyName) => {
        ssmRole.addManagedPolicy(iam.ManagedPolicy.fromAwsManagedPolicyName(policyName));
      }
    );

    new BastionStack(this, 'BastionStack', {
      amiId: settings.bastionAmiId,
      keyPairName: settings.bastionKeyPairName,
      securityGroup: bastionSg,
      ssmRole,
      vpc: this.vpc
    });

    new InfluxDbStack(this, 'InfluxDbStack', {
      amiId: settings.influxAmiId,
      ecsCluster: this.ecsCluster,
      initBucket: settings.influx.historicalBucket,
      initMode: settings.influxInitMode,
      initOrg: settings.influx.org,
      initPassword: settings.influxInitPassword,
      initRetention: settings.influxInitRetention,
      initUsername: settings.influxInitUsername,
      keyPairName: settings.influxKeyPairName,
      port: settings.influx.port,
      securityGroup: influxSg,
      ssmRole,
      volumeId: settings.influxDataVolumeId,
      vpc: this.vpc
    });

    new cdk.CfnOutput(this, 'BastionSgIdOut', {
      value: bastionSg.securityGroupId,
      exportName: `${cdk.Stack.of(this).stackName}:BastionSgId`
    });

    new cdk.CfnOutput(this, 'InfluxSgIdOut', {
      value: influxSg.securityGroupId,
      exportName: `${cdk.Stack.of(this).stackName}:InfluxSgId`
    });
  }
}

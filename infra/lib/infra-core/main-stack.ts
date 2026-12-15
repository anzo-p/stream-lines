import * as cdk from 'aws-cdk-lib';
import * as budgets from 'aws-cdk-lib/aws-budgets';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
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

    if (this.node.tryGetContext('enableIEndpoints') === 'true') {
      new InterfaceEndpointsStack(this, 'InterfaceEndpointsStack', { influxSecurityGroup: influxSg, vpc: this.vpc });
    }

    const amazonLinuxPinnedInContext = ec2.MachineImage.latestAmazonLinux2023({
      cachedInContext: true,
      cpuType: ec2.AmazonLinuxCpuType.ARM_64
    });

    new BastionStack(this, 'BastionStack', {
      machineImage: amazonLinuxPinnedInContext,
      securityGroup: bastionSg,
      vpc: this.vpc
    });

    new InfluxDbStack(this, 'InfluxDbStack', {
      ecsCluster: this.ecsCluster,
      initBucket: settings.influx.historicalBucket,
      initMode: settings.influxInitMode,
      initOrg: settings.influx.org,
      initRetention: settings.influxInitRetention,
      initUsername: settings.influxInitUsername,
      keyPairName: settings.influxKeyPairName,
      machineImage: amazonLinuxPinnedInContext,
      port: settings.influx.port,
      securityGroup: influxSg,
      volumeId: settings.influxDataVolumeId,
      vpc: this.vpc
    });

    new cdk.CfnOutput(this, 'InfluxSgIdOut', {
      value: influxSg.securityGroupId,
      exportName: `${cdk.Stack.of(this).stackName}:InfluxSgId`
    });

    if (settings.budgetAlertEmail) {
      this.addMonthlyBudget(settings.budgetAlertEmail, settings.budgetAlertsUsd);
    }
  }

  /** Emails when the month's actual costs pass each amount. The highest amount is the budget. */
  private addMonthlyBudget(email: string, alertsUsd: number[]) {
    new budgets.CfnBudget(this, 'MonthlyBudget', {
      budget: {
        budgetName: 'stream-lines-monthly',
        budgetType: 'COST',
        timeUnit: 'MONTHLY',
        budgetLimit: { amount: Math.max(...alertsUsd), unit: 'USD' }
      },
      notificationsWithSubscribers: alertsUsd.map((threshold) => ({
        notification: {
          comparisonOperator: 'GREATER_THAN',
          notificationType: 'ACTUAL',
          threshold,
          thresholdType: 'ABSOLUTE_VALUE'
        },
        subscribers: [{ address: email, subscriptionType: 'EMAIL' }]
      }))
    });
  }
}

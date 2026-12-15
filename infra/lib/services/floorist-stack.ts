import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as scheduler from 'aws-cdk-lib/aws-scheduler';
import { Construct } from 'constructs';
import { ParthenonStack } from '../parthenon/main-stack';
import { defineEcsWorkload, runOnSchedules } from './ecs-workload';

export type FlooristStackProps = cdk.NestedStackProps & {
  appBucket: s3.IBucket;
  ecsCluster: ecs.ICluster;
  influxBucketMarketDataHistorical: string;
  influxOrg: string;
  influxUrl: string;
  parthenon: ParthenonStack;
  securityGroup: ec2.ISecurityGroup;
};

const influxTokenSecretName = 'prod/influxdb/market-data-historical/read';

// A sync stays two hours behind the clock and exports again what may have changed since the last one.
const syncSchedule = scheduler.ScheduleExpression.cron({ minute: '35' });

export class FlooristStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: FlooristStackProps) {
    super(scope, id, props);

    const { appBucket, ecsCluster, influxBucketMarketDataHistorical, influxOrg, influxUrl, parthenon, securityGroup } =
      props;

    const floorist = defineEcsWorkload(this, {
      cpu: 512,
      environment: {
        FLOORIST_ATHENA_DATABASE: parthenon.databaseName,
        FLOORIST_OUTPUT: appBucket.s3UrlForObject(parthenon.parquetPrefix),
        INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL: influxBucketMarketDataHistorical,
        INFLUXDB_ORG: influxOrg,
        INFLUXDB_TOKEN_SECRET: influxTokenSecretName,
        INFLUXDB_URL: influxUrl
      },
      memoryLimitMiB: 1024,
      readableSecrets: [{ id: 'InfluxHistoricalRead', name: influxTokenSecretName }],
      serviceName: 'Floorist'
    });

    const tables = parthenon.tablesOwnedBy('floorist');
    for (const { name } of tables) {
      appBucket.grantRead(floorist.taskRole, `${parthenon.parquetPrefix}/${name}/*`);
      appBucket.grantPut(floorist.taskRole, `${parthenon.parquetPrefix}/${name}/*`);
    }
    floorist.taskRole.addManagedPolicy(
      iam.ManagedPolicy.fromManagedPolicyArn(this, 'ManifestPublisherPolicy', parthenon.manifestPublisherPolicyArn)
    );

    runOnSchedules(this, floorist, {
      ecsCluster,
      scheduledRuns: tables.map(({ datasetId }) => ({
        commandOverride: ['sync', '--dataset', datasetId],
        jobName: datasetId,
        schedule: syncSchedule
      })),
      securityGroup
    });
  }
}
